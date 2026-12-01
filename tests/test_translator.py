"""Tests for the single-image translation workflow."""

import asyncio
import os
from dataclasses import dataclass, field
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from json import dumps
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image
from playwright.async_api import async_playwright

from backend import translator
from backend.config import Settings
from backend.translator import TranslationAccessError, TranslationError, TranslationRetryableError
from backend.utils import ImageValidationError


def _image_bytes(image_format: str, color: str) -> bytes:
    with Image.new("RGB", (24, 18), color) as image, BytesIO() as buffer:
        image.save(buffer, format=image_format)
        return buffer.getvalue()


@dataclass
class _TranslationPage:
    output: bytes = field(default_factory=lambda: _image_bytes("PNG", "blue"))
    preview: bytes | None = None
    preview_height: str = "auto"
    show_original: bool = False
    original_preview_only: bool = False
    selected_source: str | None = None
    selected_target: str | None = None
    accepts_images: bool = True
    images_selected: bool | None = True
    rewrite_mode_url: bool = False
    landing_status: int = 200
    upload_status: int = 200
    message: str | None = None
    download_with_notice: bool = False
    show_result: bool = True
    processing_ms: int = 0
    interim_notice: str | None = None
    interim_notice_after_processing_ms: int = 0
    download_during_processing: bool = False
    visits: list[dict[str, list[str]]] = field(default_factory=list)
    uploads: list[bytes] = field(default_factory=list)
    download_requests: int = 0
    comparison_toggles: int = 0

    def handle(self, path: str, method: str, body: bytes) -> tuple[int, str, bytes]:
        url = urlsplit(path)
        if url.path == "/":
            query = parse_qs(url.query)
            self.visits.append(query)
            source = self.selected_source or query.get("sl", ["auto"])[0]
            target = self.selected_target or query.get("tl", [""])[0]
            return self.landing_status, "text/html; charset=utf-8", self.markup(source, target).encode("utf-8")
        if url.path == "/upload" and method == "POST":
            self.uploads.append(body)
            return self.upload_status, "text/plain", b""
        if url.path == "/result":
            self.download_requests += 1
            return 200, "application/octet-stream", self.output
        if url.path == "/preview":
            return 200, "application/octet-stream", self.preview or self.output
        if url.path == "/dismiss-original":
            self.comparison_toggles += 1
            return 204, "text/plain", b""
        return 404, "text/plain", b""

    def markup(self, source: str, target: str) -> str:
        current = "" if self.images_selected is None else (
            f' aria-current="{"page" if self.images_selected else "false"}"'
        )
        return f"""
        <!doctype html>
        <button aria-label="Image translation"{current}>Images</button>
        <button role="tab" aria-selected="true" data-language-code="{escape(source)}">Source</button>
        <button role="tab" aria-selected="true" data-language-code="{escape(target)}">Target</button>
        <button id="browse">Browse your files</button>
        <input id="image" type="file" accept="{'image/jpeg, image/png, image/webp' if self.accepts_images else 'application/pdf'}" hidden>
        <button id="download" aria-label="Download translation" disabled>Download</button>
        <label id="comparison" hidden><input id="show-original" type="checkbox">Show original</label>
        <img id="original" alt="Original image" hidden>
        <img id="preview" alt="{'Original image' if self.original_preview_only else 'Translated image'}"
             style="height: {self.preview_height}" hidden>
        <p id="processing" hidden>Translating...</p>
        <p id="notice" role="alert"></p>
        <script>
          if ({dumps(self.rewrite_mode_url)}) {{
            const url = new URL(location.href);
            url.searchParams.set("op", "translate");
            history.replaceState(null, "", url);
          }}
          const image = document.querySelector("#image");
          document.querySelector("#browse").addEventListener("click", () => image.click());
          const download = document.querySelector("#download");
          const message = {dumps(self.message)};
          const showResult = {dumps(self.show_result)};
          const downloadWithNotice = {dumps(self.download_with_notice)};
          const comparison = document.querySelector("#comparison");
          const showOriginal = document.querySelector("#show-original");
          const original = document.querySelector("#original");
          const preview = document.querySelector("#preview");
          const processing = document.querySelector("#processing");
          const notice = document.querySelector("#notice");
          const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
          showOriginal.addEventListener("change", () => {{
            original.hidden = !showOriginal.checked;
            if (!showOriginal.checked) fetch("/dismiss-original");
          }});

          image.addEventListener("change", async () => {{
            const response = await fetch("/upload", {{ method: "POST", body: image.files[0] }});
            if (!response.ok) return;
            if ({self.processing_ms}) {{
              processing.hidden = false;
              notice.textContent = {dumps(self.interim_notice)} ?? "";
              if ({dumps(self.download_during_processing)}) {{
                preview.src = URL.createObjectURL(image.files[0]);
                preview.hidden = false;
                download.disabled = false;
              }}
              await pause({self.processing_ms});
              processing.hidden = true;
              await pause({self.interim_notice_after_processing_ms});
              notice.textContent = "";
            }}
            if (message && !downloadWithNotice) notice.textContent = message;
            if (showResult && (!message || downloadWithNotice)) {{
              const previewResponse = await fetch("/preview");
              preview.src = URL.createObjectURL(await previewResponse.blob());
              preview.hidden = false;
              if ({dumps(self.show_original)}) {{
                original.src = URL.createObjectURL(image.files[0]);
                original.hidden = false;
                comparison.hidden = false;
                showOriginal.checked = true;
              }}
              download.disabled = false;
              if (message) notice.textContent = message;
            }}
          }});

          download.addEventListener("click", async () => {{
            const response = await fetch("/result");
            const link = document.createElement("a");
            link.href = URL.createObjectURL(await response.blob());
            link.download = "remote-filename.jpg";
            link.click();
          }});
        </script>
        """


@pytest.fixture
def site(monkeypatch):
    page = _TranslationPage()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.respond(b"")

        def do_POST(self):
            self.respond(self.rfile.read(int(self.headers.get("Content-Length", 0))))

        def respond(self, payload):
            status, content_type, body = page.handle(self.path, self.command, payload)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr(translator, "_TRANSLATE_URL", f"http://127.0.0.1:{server.server_port}/")
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield page
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def source(tmp_path):
    image = tmp_path / "poster.jpeg"
    image.write_bytes(_image_bytes("JPEG", "red"))
    return image


@pytest.fixture
def output_dir(tmp_path):
    return tmp_path / "output"


@pytest.fixture(scope="module")
def browser_session():
    with asyncio.Runner() as runner:
        playwright = runner.run(async_playwright().start())
        try:
            settings = Settings(browser_engine=os.getenv("TEST_BROWSER_ENGINE", "firefox"))
            browser = runner.run(translator.open_browser(playwright, settings, headless=True))
            try:
                yield runner, browser
            finally:
                runner.run(browser.close())
        finally:
            runner.run(playwright.stop())


@pytest.fixture
def translate(browser_session, site, source, output_dir):
    runner, browser = browser_session

    def run(*, deadline=None, **options):
        options.setdefault("timeout_seconds", 12)

        async def translate_with_deadline():
            async with asyncio.timeout(deadline):
                return await translator.translate_image(browser, source, output_dir, **options)

        return runner.run(translate_with_deadline())

    yield run
    assert browser.contexts == []


@pytest.mark.parametrize(
    ("options", "source_code", "language", "image_format", "name"),
    [
        ({}, "auto", "en", "JPEG", "poster.jpeg"),
        ({"target_language": "fr"}, "auto", "fr", "PNG", "poster.png"),
        ({"source_language": "de"}, "de", "en", "PNG", "poster.png"),
    ],
)
def test_translates_image_and_saves_actual_download_format(
    translate, site, source, output_dir, options, source_code, language, image_format, name
):
    site.output = _image_bytes(image_format, "blue")

    result = translate(**options)

    assert site.visits == [{"sl": [source_code], "tl": [language], "op": ["images"], "hl": ["en"]}]
    assert site.uploads == [source.read_bytes()]
    assert site.download_requests == 1
    assert result.target_language == language
    assert result.evidence["source_language"] == source_code
    assert result.image_info.format == image_format
    assert result.evidence["preview_matches_download"] is True
    assert result.evidence["browser"] == os.getenv("TEST_BROWSER_ENGINE", "firefox")
    assert result.evidence["upload_method"] == "image_file_input"
    assert result.evidence["uploaded_file"]["sha256"] == result.evidence["original_sha256"]
    assert result.output_path == output_dir / name
    assert result.output_path.read_bytes() == site.output
    assert list(output_dir.iterdir()) == [result.output_path]


@pytest.mark.parametrize("enabled", [False, True])
def test_browser_network_logging_is_opt_in_and_hostname_only(translate, monkeypatch, capsys, enabled):
    monkeypatch.delenv("TRANSLATION_NETWORK_DEBUG", raising=False)
    if enabled:
        monkeypatch.setenv("TRANSLATION_NETWORK_DEBUG", "true")
    translate()
    lines = capsys.readouterr().out.splitlines()
    network = [line.split() for line in lines if line.startswith("NET ")]
    assert bool(network) == enabled
    assert all(len(fields) == 4 and fields[-1] == "127.0.0.1" for fields in network)
    assert not any(line.startswith("CONSOLE") for line in lines)


def test_rejects_a_page_with_a_non_image_file_input(translate, site, output_dir):
    site.accepts_images = False

    with pytest.raises(TranslationError, match="did not open an image file chooser") as failure:
        translate(timeout_seconds=5)

    assert failure.value.code == "IMAGES_PAGE_UNVERIFIED"
    assert site.uploads == []
    assert list(output_dir.iterdir()) == []


def test_uses_the_selected_images_tab_when_the_page_rewrites_its_url(translate, site):
    site.rewrite_mode_url = True

    result = translate(source_language="es")

    assert result.output_path.read_bytes() == site.output


def test_verifies_images_mode_when_the_tab_has_no_current_marker(translate, site, source):
    site.images_selected = None

    result = translate()

    assert site.uploads == [source.read_bytes()]
    assert result.output_path.read_bytes() == site.output


def test_rejects_an_upload_when_images_tab_is_not_selected(translate, site):
    site.images_selected = False

    with pytest.raises(TranslationError, match="did not open the Images tab") as failure:
        translate()

    assert failure.value.code == "IMAGES_PAGE_UNVERIFIED"
    assert site.uploads == []


def test_leaves_existing_output_in_place(translate, site, output_dir):
    output_dir.mkdir()
    existing = output_dir / "poster.png"
    original = _image_bytes("PNG", "green")
    existing.write_bytes(original)

    result = translate()

    assert existing.read_bytes() == original
    assert result.output_path == output_dir / "poster_2.png"
    assert result.output_path.read_bytes() == site.output
    assert set(output_dir.iterdir()) == {existing, result.output_path}


def test_mismatched_target_stops_before_upload(translate, site, output_dir):
    site.selected_target = "en"

    with pytest.raises(TranslationError, match="confirm.*target fr") as failure:
        translate(target_language="fr")

    assert failure.value.code == "LANGUAGE_SELECTION_FAILED"
    assert site.uploads == []
    assert site.download_requests == 0
    assert list(output_dir.iterdir()) == []


def test_mismatched_explicit_source_stops_before_upload(translate, site):
    site.selected_source = "auto"

    with pytest.raises(TranslationError, match="confirm source de") as failure:
        translate(source_language="de")

    assert failure.value.code == "LANGUAGE_SELECTION_FAILED"
    assert site.uploads == []


def test_landing_rate_limit_stops_before_upload(translate, site, output_dir):
    site.landing_status = 429

    with pytest.raises(TranslationAccessError, match="HTTP 429"):
        translate()

    assert site.uploads == []
    assert site.download_requests == 0
    assert list(output_dir.iterdir()) == []


def test_upload_denial_stops_before_the_translation_timeout(translate, site, output_dir):
    site.upload_status = 403

    with pytest.raises(TranslationAccessError, match="HTTP 403"):
        translate(timeout_seconds=30, deadline=10)

    assert len(site.uploads) == 1
    assert site.download_requests == 0
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("message", "error_type", "error_match"),
    [
        ("Our systems have detected unusual traffic", TranslationAccessError, "access challenge"),
        ("No text found", TranslationError, "could not detect text"),
    ],
)
def test_service_notice_stops_before_download(
    translate, site, output_dir, message, error_type, error_match
):
    site.message = message

    with pytest.raises(error_type, match=error_match):
        translate()

    assert len(site.uploads) == 1
    assert site.download_requests == 0
    assert list(output_dir.iterdir()) == []


def test_cannot_detect_text_stops_an_enabled_download(translate, site, output_dir):
    site.message = "Can't detect text. This language may not be supported."
    site.download_with_notice = True

    with pytest.raises(TranslationError, match="could not detect text") as failure:
        translate()

    assert failure.value.code == "NO_TEXT_DETECTED"
    assert len(site.uploads) == 1
    assert site.download_requests == 0
    assert list(output_dir.iterdir()) == []


def test_waits_for_the_final_result_when_an_interim_notice_outlasts_processing(translate, site):
    site.processing_ms = 850
    site.interim_notice = "Can't detect text. This language may not be supported."
    site.interim_notice_after_processing_ms = 525

    result = translate(timeout_seconds=7)

    assert result.evidence["processing_indicator_seen"] is True
    assert site.download_requests == 1
    assert result.output_path.read_bytes() == site.output


def test_waits_for_processing_when_a_placeholder_can_be_downloaded(translate, site):
    site.processing_ms = 1600
    site.download_during_processing = True

    result = translate(timeout_seconds=7)

    assert site.download_requests == 1
    assert result.evidence["preview_matches_download"] is True


def test_browser_disconnect_leaves_no_partial_image_and_can_retry(site, source, output_dir):
    async def verify():
        site.processing_ms = 10000
        async with async_playwright() as playwright:
            browser = await playwright.firefox.launch(headless=True)
            try:
                running = asyncio.create_task(translator.translate_image(browser, source, output_dir, timeout_seconds=12))
                async with asyncio.timeout(8):
                    while not site.uploads and not running.done():
                        await asyncio.sleep(0.05)
                assert site.uploads and not running.done()
            finally:
                await browser.close()
            with pytest.raises(TranslationRetryableError):
                await running
            assert list(output_dir.iterdir()) == []

            site.processing_ms = 0
            replacement = await playwright.firefox.launch(headless=True)
            try:
                result = await translator.translate_image(replacement, source, output_dir, timeout_seconds=12)
                assert result.output_path.read_bytes() == site.output
                assert len(site.uploads) == 2 and site.download_requests == 1
            finally:
                await replacement.close()

    asyncio.run(verify())


def test_notice_during_unfinished_processing_results_in_a_timeout(translate, site, output_dir):
    site.processing_ms = 10000
    site.interim_notice = "No text found"

    with pytest.raises(TranslationError, match="wait for a translated image") as failure:
        translate(timeout_seconds=3)

    assert failure.value.code == "TRANSLATION_TIMEOUT"
    assert failure.value.evidence["processing_indicator_seen"] is True
    assert site.download_requests == 0
    assert list(output_dir.iterdir()) == []


def test_invalid_download_is_removed(translate, site, output_dir):
    site.preview = _image_bytes("PNG", "blue")
    site.output = b"<html>Download failed</html>"

    with pytest.raises(TranslationError, match="returned an invalid image") as failure:
        translate()

    assert failure.value.code == "DOWNLOAD_FAILED"
    assert site.download_requests == 1
    assert list(output_dir.iterdir()) == []


def test_missing_result_times_out_and_removes_staging_file(translate, site, output_dir):
    site.show_result = False

    with pytest.raises(TranslationError, match="Timed out trying to wait for a translated image") as failure:
        translate(timeout_seconds=3)

    assert failure.value.code == "TRANSLATION_TIMEOUT"
    assert len(site.uploads) == 1
    assert site.download_requests == 0
    assert list(output_dir.iterdir()) == []


def test_invalid_source_stops_before_opening_the_page(translate, site, source, output_dir):
    source.write_bytes(b"not an image")

    with pytest.raises(ImageValidationError, match="could not decode"):
        translate()

    assert site.visits == []
    assert not output_dir.exists()


def test_unchanged_download_is_rejected_and_captures_debug_images(
    translate, site, source, output_dir, tmp_path,
):
    site.output = source.read_bytes()
    site.preview_height = "960px"
    screenshots = tmp_path / "debug"
    with pytest.raises(TranslationError, match="same pixels") as failure:
        translate(debug_directory=screenshots)
    assert failure.value.code == "UNCHANGED_OUTPUT"
    evidence = failure.value.evidence
    assert evidence["original_sha256"] == evidence["output_sha256"]
    assert evidence["translation_seconds"] >= 0
    assert evidence["download_seconds"] >= 0
    assert set(path.name for path in screenshots.glob("*.png")) == {
        "01-languages.png", "02-uploaded.png", "03-translated-preview.png", "04-failure.png",
    }
    with Image.open(screenshots / "03-translated-preview.png") as screenshot:
        assert screenshot.height >= 960
    assert list(output_dir.iterdir()) == []


def test_rejects_download_that_differs_from_the_preview(translate, site, output_dir):
    site.preview = _image_bytes("PNG", "green")

    with pytest.raises(TranslationError, match="differs from the translated preview") as failure:
        translate()

    assert failure.value.code == "DOWNLOAD_FAILED"
    assert failure.value.evidence["preview_matches_download"] is False
    assert list(output_dir.iterdir()) == []


def test_disables_show_original_before_validating_the_preview(translate, site):
    site.show_original = True

    result = translate()

    assert site.comparison_toggles == 1
    assert result.evidence["preview_matches_download"] is True


def test_original_only_preview_causes_no_download(translate, site):
    site.original_preview_only = True

    with pytest.raises(TranslationError, match="confirm the translated preview") as failure:
        translate(timeout_seconds=3)

    assert failure.value.code == "IMAGES_PAGE_UNVERIFIED"
    assert site.download_requests == 0
