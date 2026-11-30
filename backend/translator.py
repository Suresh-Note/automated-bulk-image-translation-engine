"""Upload, translate, and download one image through Google Translate."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from http.client import HTTPConnection
import json
import mimetypes
import os
from shutil import copyfile
from socket import gethostbyname
from tempfile import TemporaryDirectory
from urllib.parse import urlunsplit
from base64 import b64decode
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import count
from math import isfinite
from os import link
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from time import perf_counter
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.async_api import Browser, Error as PlaywrightError, Page, Response
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import Playwright, async_playwright

from backend.config import SETTINGS, Settings
from backend.utils import (
    ImageInfo,
    ImageValidationError,
    OutputValidationError,
    output_image_name,
    sha256_file,
    translation_languages,
    validate_image,
    validate_translation_output,
)


_TRANSLATE_URL = "https://translate.google.com/"
_BROWSE_LABEL = re.compile(r"^Browse your (?:files|computer)$", re.IGNORECASE)
_IMAGE_FILE_INPUT = 'input[type="file"][accept*="image/"]'
_DOWNLOAD_LABEL = re.compile(
    r"^(?:Download translation(?: image)?|Download translated image)$", re.IGNORECASE
)
_SHOW_ORIGINAL_LABEL = re.compile(r"^(Show|Hide) original(?: (?:text|image))?$", re.IGNORECASE)
_PROCESSING_LABEL = re.compile(r"^Translating(?:\s*(?:\.{3}|…))?$", re.IGNORECASE)
_RESULT_POLL_SECONDS = 0.2
_RESULT_SETTLE_SECONDS = 0.75
_NOTICE_SETTLE_SECONDS = 3.0
_ACCESS_MESSAGE = re.compile(
    r"unusual traffic|too many requests|access denied|verify (?:that )?you are (?:a )?human",
    re.IGNORECASE,
)
_TRANSLATION_FAILURE = re.compile(
    r"^(?:Couldn.t|Can.t|Cannot|Unable to) translate (?:this |the )?image\b",
    re.IGNORECASE,
)
_NO_TEXT_NOTICE = re.compile(
    r"^(?:No text (?:found|detected)|(?:Couldn['’]t|Can['’]t|Cannot|Unable to) detect "
    r"(?:any )?text)\b",
    re.IGNORECASE,
)
_RESTRICTED_STATUS_CODES = {401, 403, 429}
_PREVIEW_IMAGE = r"""({minWidth, minHeight}) => {
    const candidates = [];
    for (const element of document.querySelectorAll("img, canvas")) {
        const box = element.getBoundingClientRect();
        if (!box.width || !box.height || !element.checkVisibility({visibilityProperty: true})) continue;
        const label = [element.alt, element.title, element.getAttribute("aria-label")].join(" ");
        if (/\b(?:original|source) (?:image|preview)\b/i.test(label)) continue;
        const labelledResult = /\b(?:translated (?:image|preview)|translation (?:result|preview))\b/i.test(label);
        const canvas = element instanceof HTMLCanvasElement;
        const width = canvas ? element.width : element.naturalWidth;
        const height = canvas ? element.height : element.naturalHeight;
        if (width < minWidth || height < minHeight || !width || !height) continue;
        if (!labelledResult && !canvas && !/^(?:blob:|data:image\/)/i.test(element.currentSrc)) continue;
        candidates.push({element, width, height, labelledResult});
    }
    const labelled = candidates.filter(item => item.labelledResult);
    const results = labelled.length ? labelled : candidates;
    if (results.length !== 1) return null;
    const {element, width, height} = results[0];
    const scale = Math.min(1, 640 / Math.max(width, height));
    const sample = document.createElement("canvas");
    sample.width = Math.max(1, Math.round(width * scale));
    sample.height = Math.max(1, Math.round(height * scale));
    try {
        sample.getContext("2d").drawImage(element, 0, 0, sample.width, sample.height);
        return {width, height, png: sample.toDataURL("image/png").split(",")[1]};
    } catch {
        return null;
    }
}"""


class TranslationError(Exception):
    """The browser or its download could not produce a validated result."""

    default_code = "TRANSLATION_FAILED"

    def __init__(self, message: str, *, code: str | None = None, evidence: dict | None = None) -> None:
        super().__init__(message)
        self.code = code or self.default_code
        self.evidence = evidence or {}


class TranslationAccessError(TranslationError):
    """Google restricted access or redirected away from the translation page."""

    default_code = "ACCESS_RESTRICTED"


class TranslationRetryableError(TranslationError):
    """A temporary service, browser, or timeout failure."""

    default_code = "SERVICE_UNAVAILABLE"


class TranslationInterfaceError(TranslationError):
    """The expected page controls or language selection could not be confirmed."""

    default_code = "IMAGES_PAGE_UNVERIFIED"


@dataclass(frozen=True, slots=True)
class TranslationResult:
    output_path: Path
    target_language: str
    image_info: ImageInfo
    evidence: dict = field(default_factory=dict)


async def _capture(page: Page, directory: Path | None, name: str, evidence: dict) -> None:
    if directory is None or page.is_closed():
        return
    with suppress(OSError, PlaywrightError):
        directory.mkdir(parents=True, exist_ok=True)
        screenshot = directory / f"{name}.png"
        await page.screenshot(path=screenshot, full_page=True, timeout=2000, animations="disabled")
        screenshots = evidence.setdefault("screenshots", [])
        if str(screenshot) not in screenshots:
            screenshots.append(str(screenshot))


async def translate_image(
    browser: Browser,
    source_path: str | Path,
    output_dir: str | Path,
    *,
    source_language: str = "auto",
    target_language: str = "en",
    timeout_seconds: float = 90,
    debug_directory: Path | None = None,
) -> TranslationResult:
    """Translate one image in an isolated Playwright browser context."""
    source_code, language = translation_languages(source_language, target_language)
    if not isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("The translation timeout must be a positive number.")

    source = Path(source_path).absolute()
    original = await asyncio.to_thread(validate_image, source)
    original_hash = await asyncio.to_thread(sha256_file, source)
    evidence = {
        "browser": browser.browser_type.name,
        "browser_version": browser.version,
        "original_sha256": original_hash,
    }
    destination = Path(output_dir).absolute()
    try:
        destination.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            prefix=".translation-", suffix=".part", dir=destination, delete=False
        ) as temporary:
            staged = Path(temporary.name)
    except OSError as error:
        raise TranslationError(f"Could not create a download in {destination}.") from error

    try:
        async with await browser.new_context(accept_downloads=True, locale="en-US") as context:
            page = await context.new_page()
            try:
                preview = await _download_translation(
                    page, source, original, staged, source_code, language, timeout_seconds,
                    evidence, debug_directory,
                )
                image_info, comparison = await asyncio.to_thread(
                    validate_translation_output, source, staged,
                    preview=preview, require_matching_extension=False,
                )
                evidence.update(comparison)
                if comparison["original_sha256"] != original_hash:
                    raise TranslationError("The input file changed during this attempt.", code="INPUT_CHANGED")
            except OutputValidationError as error:
                evidence.update(error.evidence)
                await _capture(page, debug_directory, "04-failure", evidence)
                raise TranslationError(str(error), code=error.code, evidence=evidence) from error
            except TranslationError as error:
                await _capture(page, debug_directory, "04-failure", evidence)
                error.evidence = {**evidence, **error.evidence}
                raise

        preferred_name = Path(output_image_name(source, image_info.format))
        for number in count(1):
            stem = preferred_name.stem if number == 1 else f"{preferred_name.stem}_{number}"
            output_path = destination / f"{stem}{preferred_name.suffix}"
            try:
                link(staged, output_path)
            except FileExistsError:
                continue
            return TranslationResult(output_path, language, image_info, evidence)
    except OSError as error:
        raise TranslationError(f"Could not save the translated image in {destination}.") from error
    except PlaywrightError as error:
        raise TranslationRetryableError("The browser could not open or close the translation page.") from error
    finally:
        staged.unlink(missing_ok=True)


async def _download_translation(
    page: Page, source: Path, original: ImageInfo, staged: Path, source_code: str, language: str,
    timeout_seconds: float, evidence: dict, debug_directory: Path | None,
) -> bytes:
    endpoint = urlsplit(_TRANSLATE_URL)
    query = urlencode({"sl": source_code, "tl": language, "op": "images", "hl": "en"})
    page.set_default_timeout(timeout_seconds * 1000)

    access_notice = page.get_by_text(_ACCESS_MESSAGE).or_(
        page.locator('#captcha-form, input[name="captcha"], iframe[title*="recaptcha challenge" i]')
    ).filter(visible=True).first
    failure_notice = page.get_by_text(_TRANSLATION_FAILURE).filter(visible=True).first
    no_text_notice = page.get_by_text(_NO_TEXT_NOTICE).filter(visible=True).first
    processing = page.get_by_text(_PROCESSING_LABEL).filter(visible=True).first
    images_tab = page.get_by_role("button", name="Image translation", exact=True).filter(visible=True)
    browse = page.get_by_role("button", name=_BROWSE_LABEL).filter(visible=True)
    source_selected = page.locator(
        f'[role="tab"][aria-selected="true"][data-language-code="{source_code}" i]:visible'
    ).first
    target_selected = page.locator(
        f'[role="tab"][aria-selected="true"][data-language-code="{language}" i]:visible'
    ).first
    download = page.get_by_role("button", name=_DOWNLOAD_LABEL).or_(
        page.get_by_role("link", name=_DOWNLOAD_LABEL)
    ).and_(page.locator(':not([disabled], [aria-disabled="true"])')).filter(visible=True)
    comparison_toggle = page.get_by_role("button", name=_SHOW_ORIGINAL_LABEL).or_(
        page.get_by_role("switch", name=_SHOW_ORIGINAL_LABEL)
    ).or_(page.get_by_role("checkbox", name=_SHOW_ORIGINAL_LABEL)).filter(visible=True)

    restricted_status: int | None = None
    restriction_received = asyncio.Event()
    upload_started = False

    def record_restriction(response: Response) -> None:
        nonlocal restricted_status
        hostname = urlsplit(response.url).hostname or ""
        if (
            upload_started and response.status in _RESTRICTED_STATUS_CODES
            and response.request.resource_type in {"fetch", "xhr"}
            and (
                hostname == endpoint.hostname or (
                    endpoint.hostname == "translate.google.com"
                    and hostname.startswith("translate") and hostname.endswith(".googleapis.com")
                )
            )
        ):
            restricted_status = response.status
            restriction_received.set()

    async def check_access() -> None:
        if restricted_status is not None:
            raise TranslationAccessError(f"Google Translate restricted access (HTTP {restricted_status}).")
        current = urlsplit(page.url)
        if current.scheme in {"http", "https"} and (
            current.scheme, current.netloc, current.path
        ) != (endpoint.scheme, endpoint.netloc, endpoint.path):
            raise TranslationAccessError("Google Translate redirected away from the Images page.")
        if await access_notice.is_visible():
            raise TranslationAccessError("Google Translate displayed an access challenge.")

    async def translation_state() -> str | None:
        if await processing.is_visible():
            evidence["processing_indicator_seen"] = True
            return "processing"
        if await no_text_notice.is_visible():
            return "no_text"
        if await failure_notice.is_visible():
            return "failed"
        return "ready" if await download.first.is_visible() else None

    page.on("response", record_restriction)
    if os.getenv("TRANSLATION_NETWORK_DEBUG", "").lower() == "true":
        page.on(
            "response",
            lambda response: print("NET", response.status, response.request.resource_type, urlsplit(response.url).hostname)
            if response.request.resource_type in ("fetch", "xhr") else None,
        )
        page.on("requestfailed", lambda request: print("REQFAIL", request.resource_type, urlsplit(request.url).hostname))
    stage = "open Google Translate Images"
    translation_start = download_start = None
    try:
        async with asyncio.timeout(timeout_seconds):
            response = await page.goto(f"{_TRANSLATE_URL}?{query}", wait_until="domcontentloaded")
            if response is not None and response.status in _RESTRICTED_STATUS_CODES:
                restricted_status = response.status
            await check_access()
            if response is not None and not response.ok:
                error_type = TranslationRetryableError if response.status >= 500 else TranslationError
                raise error_type(f"Google Translate returned HTTP {response.status}.")

            stage = "find the image upload and language controls"
            await browse.or_(access_notice).first.wait_for(state="visible")
            await check_access()
            if await images_tab.count() != 1:
                raise TranslationInterfaceError("Google Translate did not open the Images tab.")
            current_tab = await images_tab.get_attribute("aria-current")
            images_url = parse_qs(urlsplit(page.url).query).get("op") == ["images"]
            if current_tab != "page" and (current_tab is not None or not images_url):
                raise TranslationInterfaceError("Google Translate did not open the Images tab.")
            if not await source_selected.is_visible() or not await target_selected.is_visible():
                source_label = "automatic detection" if source_code == "auto" else f"source {source_code}"
                raise TranslationInterfaceError(
                    f"Could not confirm {source_label} and target {language}.", code="LANGUAGE_SELECTION_FAILED"
                )
            evidence["source_language_mode"] = "auto" if source_code == "auto" else "explicit"
            evidence["source_language"] = source_code
            evidence["target_language"] = language
            await _capture(page, debug_directory, "01-languages", evidence)
            if await download.count():
                raise TranslationInterfaceError("A download was already available before upload.")

            stage = "open the image file chooser"
            image_inputs = page.locator(_IMAGE_FILE_INPUT)
            if await image_inputs.count() == 1:
                file_input = await image_inputs.element_handle()
                upload_method = "image_file_input"
            else:
                async with page.expect_file_chooser() as chooser_event:
                    await browse.click()
                file_input = (await chooser_event.value).element
                upload_method = "browse_file_chooser"
            await check_access()
            if not await file_input.evaluate("(node, selector) => node.matches(selector)", _IMAGE_FILE_INPUT):
                raise TranslationInterfaceError("Browse your files did not open an image file chooser.")

            stage = "upload the image"
            await file_input.evaluate("""node => {
                node.addEventListener("change", () => {
                    node.__imageTranslateSelectedFile = node.files[0];
                }, {capture: true, once: true});
            }""")
            upload_started = True
            translation_start = perf_counter()
            if os.getenv("DOCKER_WINDOWS_CHROME_DIR"):
                await file_input.set_input_files({
                    "name": source.name,
                    "mimeType": mimetypes.guess_type(source.name)[0] or "application/octet-stream",
                    "buffer": await asyncio.to_thread(source.read_bytes),
                })
            else:
                await file_input.set_input_files(source)
            evidence["processing_indicator_seen"] = await processing.is_visible()
            uploaded = await file_input.evaluate("""async node => {
                const file = node.__imageTranslateSelectedFile;
                delete node.__imageTranslateSelectedFile;
                if (!file) return null;
                const hash = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
                return {name: file.name, size: file.size,
                    sha256: Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("")};
            }""")
            if uploaded is None or (uploaded["name"], uploaded["size"], uploaded["sha256"]) != (
                source.name, original.size_bytes, evidence["original_sha256"]
            ):
                raise TranslationError("The browser selected a different input file.", code="UPLOAD_MISMATCH")
            evidence["upload_method"] = upload_method
            evidence["uploaded_file"] = uploaded
            await _capture(page, debug_directory, "02-uploaded", evidence)

            stage = "wait for a translated image"
            stable_state, stable_since = None, perf_counter()
            preview_bounds = {
                "minWidth": max(1, min(original.width, 64)),
                "minHeight": max(1, min(original.height, 64)),
            }
            while True:
                await check_access()
                state = await translation_state()
                now = perf_counter()
                if state != stable_state:
                    stable_state, stable_since = state, now
                    stage = "wait for a translated image"
                stable_seconds = now - stable_since

                if state in {"no_text", "failed"} and stable_seconds >= _NOTICE_SETTLE_SECONDS:
                    await check_access()
                    if state == "no_text":
                        raise TranslationError(
                            "Google Translate could not detect text in this image.", code="NO_TEXT_DETECTED"
                        )
                    raise TranslationError("Google Translate did not produce a translated image.")

                if state == "ready" and stable_seconds >= _RESULT_SETTLE_SECONDS:
                    stage = "confirm the translated preview"
                    if await comparison_toggle.count() == 1 and await comparison_toggle.evaluate(
                        """node => node.checked === true || ["aria-checked", "aria-pressed"]
                            .some(name => node.getAttribute(name) === "true") ||
                            /^Hide original/i.test(node.getAttribute("aria-label") || node.textContent.trim())"""
                    ):
                        await comparison_toggle.click()
                    preview = await page.evaluate(_PREVIEW_IMAGE, preview_bounds)
                    if preview is not None:
                        await _capture(page, debug_directory, "03-translated-preview", evidence)
                        await check_access()
                        if await translation_state() == "ready":
                            break
                        stable_state, stable_since = None, perf_counter()
                        stage = "wait for a translated image"

                with suppress(TimeoutError):
                    await asyncio.wait_for(restriction_received.wait(), timeout=_RESULT_POLL_SECONDS)

            if not await target_selected.is_visible():
                raise TranslationInterfaceError(
                    f"Could not confirm the result uses target {language}.", code="LANGUAGE_SELECTION_FAILED"
                )
            if source_code != "auto" and not await source_selected.is_visible():
                raise TranslationInterfaceError(
                    f"Could not confirm the result uses source {source_code}.", code="LANGUAGE_SELECTION_FAILED"
                )

            evidence["preview_size"] = [preview["width"], preview["height"]]
            evidence["translation_seconds"] = round(perf_counter() - translation_start, 3)
            stage = "download the translated image"
            if await download.count() != 1:
                raise TranslationInterfaceError("Could not isolate the translated image download control.")
            download_start = perf_counter()
            async with _download_folder(page) as shared:
                async with page.expect_download() as pending_download:
                    await download.click()
                downloaded = await pending_download.value
                evidence["suggested_filename"] = downloaded.suggested_filename
                if shared is None:
                    await downloaded.save_as(staged)
                else:
                    if await downloaded.failure():
                        raise TranslationRetryableError("Chrome did not finish downloading the image.")
                    files = list(shared.iterdir())
                    if len(files) != 1 or not files[0].is_file() or files[0].suffix == ".crdownload":
                        raise TranslationRetryableError("The Chrome download could not be located.")
                    await asyncio.to_thread(copyfile, files[0], staged)
            await check_access()
            if await translation_state() in {"processing", "no_text", "failed"}:
                raise TranslationRetryableError(
                    "The translation page changed while the image was downloading.", code="DOWNLOAD_FAILED"
                )
            return b64decode(preview["png"])
    except (TimeoutError, PlaywrightTimeoutError) as error:
        await check_access()
        if stage in {"find the image upload and language controls", "open the image file chooser",
                     "confirm the translated preview"}:
            raise TranslationInterfaceError(f"Timed out trying to {stage}.") from error
        code = "DOWNLOAD_FAILED" if download_start is not None else "TRANSLATION_TIMEOUT"
        raise TranslationRetryableError(f"Timed out trying to {stage}.", code=code) from error
    except PlaywrightError as error:
        if not page.is_closed():
            await check_access()
        code = "DOWNLOAD_FAILED" if download_start is not None else "SERVICE_UNAVAILABLE"
        raise TranslationRetryableError(f"The browser could not {stage}.", code=code) from error
    finally:
        if translation_start is not None:
            evidence.setdefault("translation_seconds", round(perf_counter() - translation_start, 3))
        if download_start is not None:
            evidence["download_seconds"] = round(perf_counter() - download_start, 3)


@asynccontextmanager
async def _download_folder(page: Page):
    windows_root = os.getenv("DOCKER_WINDOWS_CHROME_DIR")
    if not windows_root:
        yield None
        return
    # Chrome writes on Windows. Give this browser context its own shared folder.
    with TemporaryDirectory(dir="/chrome-downloads") as directory:
        folder = Path(directory)
        session = await page.context.new_cdp_session(page)
        try:
            info = await session.send("Target.getTargetInfo")
            await session.send("Browser.setDownloadBehavior", {
                "behavior": "allowAndName", "eventsEnabled": True,
                "browserContextId": info["targetInfo"]["browserContextId"],
                "downloadPath": windows_root.rstrip("/\\") + "\\" + folder.name,
            })
            yield folder
        finally:
            await session.detach()


def _desktop_chrome_endpoint() -> str:
    connection = HTTPConnection("host.docker.internal", 9222, timeout=5)
    try:
        connection.request("GET", "/json/version", headers={"Host": "localhost"})
        response = connection.getresponse()
        if response.status != 200:
            raise OSError("Desktop Chrome discovery failed.")
        path = urlsplit(json.load(response)["webSocketDebuggerUrl"]).path
        return urlunsplit(("ws", f"{gethostbyname('host.docker.internal')}:9222", path, "", ""))
    finally:
        connection.close()


async def open_browser(playwright: Playwright, settings: Settings, *, headless: bool) -> Browser:
    if settings.chrome_cdp:
        endpoint = "http://127.0.0.1:9222"
        if os.getenv("DOCKER_WINDOWS_CHROME_DIR"):
            endpoint = await asyncio.to_thread(_desktop_chrome_endpoint)
        return await playwright.chromium.connect_over_cdp(endpoint, timeout=10000)
    return await playwright.firefox.launch(headless=headless, timeout=30000)


async def _run_once(args: argparse.Namespace) -> TranslationResult:
    async with async_playwright() as playwright:
        async with await open_browser(playwright, SETTINGS, headless=args.headless) as browser:
            return await translate_image(
                browser, args.image, args.output_dir, source_language=args.source,
                target_language=args.target, debug_directory=args.debug_dir,
                timeout_seconds=SETTINGS.timeout_seconds,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Translate one image through Google Translate.")
    parser.add_argument("image", type=Path, help="Path to a JPG, JPEG, PNG, or WebP image")
    parser.add_argument("--source", default="auto", help="Source language code (default: auto)")
    parser.add_argument("--target", default="en", help="Target language code (default: en)")
    parser.add_argument("--output-dir", type=Path, default=SETTINGS.state_dir / "review")
    parser.add_argument("--debug-dir", type=Path, help="Folder for browser screenshots")
    parser.add_argument("--headless", action="store_true", default=SETTINGS.headless, help="Run Firefox without a window")
    args = parser.parse_args()
    try:
        result = asyncio.run(_run_once(args))
    except (TranslationError, ImageValidationError, PlaywrightError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(result.output_path)


if __name__ == "__main__":
    main()
