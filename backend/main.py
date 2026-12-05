"""Local FastAPI service and durable single-worker batch processing."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
import csv
from hashlib import sha256
from io import StringIO
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from shutil import copyfileobj, rmtree
from sqlite3 import IntegrityError
from tempfile import NamedTemporaryFile
from threading import Lock, RLock, Semaphore
from time import monotonic, time
from typing import Annotated, Literal
from uuid import uuid4
from zipfile import ZipFile

import re
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import FileResponse
from playwright.async_api import Error as PlaywrightError, async_playwright
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from backend.config import BACKEND_PORT, SETTINGS, Settings
from backend.auth import Authenticator, Identity
from backend.admin import member_router
from backend.database import Database, MemberLimitError
from backend.translator import (
    TranslationAccessError,
    TranslationError,
    TranslationInterfaceError,
    TranslationRetryableError,
    TranslationResult,
    open_browser,
    translate_image,
)
from backend.utils import (
    ImageValidationError,
    OutputValidationError,
    available_translations,
    copy_image_atomically,
    output_image_name,
    save_png,
    sha256_file,
    supported_image_name,
    translation_languages,
    unique_png_name,
    validate_image,
    validate_translation_output,
)

_EXPORTABLE = {"completed", "completed_with_errors"}
_FINISHED = _EXPORTABLE | {"failed", "already_target", "cancelled"}
MAX_UPLOAD_BYTES = 128 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 256 * 1024
API_VERSION = "0.6.0"


class BatchRequest(BaseModel):
    source_language: str | None = Field(default="auto", max_length=64)
    target_language: str | None = Field(default=None, max_length=64)
    files: list[str] | None = Field(default=None, max_length=100)
    request_key: str | None = Field(default=None, min_length=1, max_length=128)


class ImageReview(BaseModel):
    decision: Literal["approve", "reject", "already_target"]
    note: str = Field(default="", max_length=500)


class LanguagePreset(BaseModel):
    source: str = Field(max_length=64)
    target: str = Field(max_length=64)
    action: Literal["save", "remove"]


class UploadCheck(BaseModel):
    hashes: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = Field(min_length=1, max_length=100)
    source_language: str = Field(max_length=64)
    target_language: str = Field(max_length=64)


class UploadParser(MultiPartParser):
    spool_max_size = UPLOAD_CHUNK_BYTES
    finished = False

    def on_end(self) -> None:
        self.finished = True


@contextmanager
def worker_lock(path: Path):
    """Hold a process lock until the service exits or Windows releases the file handle."""
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                from msvcrt import LK_NBLCK, locking

                locking(handle.fileno(), LK_NBLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, flock

                flock(handle.fileno(), LOCK_EX | LOCK_NB)
        except OSError as error:
            raise RuntimeError(f"A backend already owns the data directory {path.parent}.") from error
        yield


def migrate_working_files(data: Path, state: Path) -> None:
    names = (".staging", "failed", "logs", "reports", "review", "translator.db",
             "translator.db-wal", "translator.db-shm", "translator.db-journal")
    moves = [(data / name, state / name) for name in names
             if (data / name).exists() or (data / name).is_symlink()]
    legacy_lock = data / ".worker.lock"
    if not moves and not legacy_lock.exists():
        return
    if legacy_lock.resolve() != legacy_lock:
        raise ValueError("The legacy worker lock must be inside the data directory.")
    with worker_lock(legacy_lock):
        for source, destination in moves:
            if source.resolve() != source or destination.resolve() != destination:
                raise ValueError(f"Cannot move the linked working path {source}.")
            if destination.exists():
                raise FileExistsError(f"Cannot migrate {source} because {destination} already exists.")
        for source, destination in moves:
            source.rename(destination)
    legacy_lock.unlink()


@asynccontextmanager
async def browser_session(settings: Settings):
    async with AsyncExitStack() as resources:
        playwright = browser = None

        async def translate(
            source: Path, destination: Path, target: str, *, source_language: str,
            debug_directory: Path,
        ) -> TranslationResult:
            nonlocal playwright, browser
            try:
                if playwright is None:
                    playwright = await resources.enter_async_context(async_playwright())
                if browser is None or not browser.is_connected():
                    browser = await resources.enter_async_context(
                        await open_browser(playwright, settings, headless=settings.headless)
                    )
            except (OSError, PlaywrightError) as error:
                raise TranslationRetryableError(f"Could not open the translation browser: {error}") from error
            try:
                return await translate_image(
                    browser, source, destination, source_language=source_language, target_language=target,
                    timeout_seconds=settings.timeout_seconds,
                    debug_directory=debug_directory if settings.debug else None,
                )
            except TranslationRetryableError as error:
                if error.code == "BROWSER_SESSION_FAILED" and not settings.chrome_cdp:
                    failed_browser, browser = browser, None
                    try:
                        await failed_browser.close()
                    except PlaywrightError:
                        pass  # A crashed browser can disconnect during cleanup.
                raise

        yield translate


class BatchService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.data_dir
        self.state = settings.state_dir
        self.db = Database(self.state / "translator.db")
        self.wake = asyncio.Event()
        self.stopping = False
        self.submit_lock = RLock()
        self.review_lock = Lock()
        self.artifact_lock = Lock()
        self.png_export_slot = Semaphore(1)
        self.log = logging.Logger("image_translator", logging.INFO)

    def initialize(self) -> RotatingFileHandler:
        for directory in (self.root, self.state):
            directory.mkdir(parents=True, exist_ok=True)
        if self.state.resolve() != self.state:
            raise ValueError("The translation state directory must be a local working directory.")
        migrate_working_files(self.root, self.state)
        for directory in ("input", "output", "translated_png"):
            (self.root / directory).mkdir(exist_ok=True)
        for directory in ("failed", "logs", "reports", "review", ".staging"):
            (self.state / directory).mkdir(exist_ok=True)
        self.db.initialize()
        self.db.recover()
        handler = RotatingFileHandler(
            self.state / "logs" / "translator.log", maxBytes=2_000_000, backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        self.log.addHandler(handler)
        for batch_id in self.db.audit_unverified_results():
            archive = self.state / "reports" / f"{batch_id}.zip"
            if archive.is_file():
                retired = self.state / "failed" / batch_id / "unverified-previous-export.zip"
                try:
                    retired.parent.mkdir(parents=True, exist_ok=True)
                    archive.replace(retired)
                except OSError:
                    self.log.exception("Could not move the retired ZIP for batch %s", batch_id)
            try:
                self.export_completed_batch(batch_id)
            except (OSError, ValueError):
                self.log.exception("Could not refresh the migrated report for batch %s", batch_id)
            self.log.warning("Reclassified unverified results from batch %s.", batch_id)
        return handler

    def folder(self, kind: str, owner: str) -> Path:
        base = (self.root if kind == "output" else self.state) / kind
        return base / owner if owner else base

    def inputs(self, owner: str = "") -> list[str]:
        directory = self.settings.input_directory(owner)
        if not directory.is_dir():
            return []
        return sorted(
            (path.name for path in directory.iterdir()
             if supported_image_name(path.name) and path.is_file() and not path.is_symlink()),
            key=lambda name: (name.casefold(), name),
        )

    def submit_upload(self, files: list[UploadFile], request: BatchRequest, owner: str, resume: bool = False) -> str:
        incoming = self.state / ".incoming" / (owner or "local")
        incoming.mkdir(parents=True, exist_ok=True)
        if incoming.resolve() != incoming:
            raise ValueError("The upload directory must be inside this workspace.")
        folder = incoming / uuid4().hex[:16]
        folder.mkdir()
        try:
            sources = []
            for index, file in enumerate(files):
                name = (file.filename or "").rsplit("/", 1)[-1]
                if (not supported_image_name(name) or re.search(r'[<>:"\\|?*\x00-\x1f]', name)
                    or re.match(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\.", name, re.IGNORECASE)):
                    raise ValueError("Use valid JPG, JPEG, PNG, or WebP filenames.")
                source = folder / str(index) / name
                source.parent.mkdir()
                with source.open("xb") as destination:
                    copyfileobj(file.file, destination, UPLOAD_CHUNK_BYTES)
                validate_image(source)
                sources.append(source)
            if resume:
                language, target = translation_languages(request.source_language, request.target_language or self.settings.default_target)
                hashes = [sha256_file(path) for path in sources]
                with self.submit_lock:
                    known = self.db.submitted_images(hashes, language, target, owner)
                    missing = [path for path, digest in zip(sources, hashes) if digest not in known]
                    return self.commit_upload(missing, request, owner) if missing else known[hashes[0]]
            return self.commit_upload(sources, request, owner)
        finally:
            if folder.resolve().parent == incoming:
                try:
                    rmtree(folder)
                except OSError:
                    self.log.exception("Could not remove the staged upload directory.")

    def commit_upload(self, sources: list[Path], request: BatchRequest, owner: str) -> str:
        directory = self.settings.input_directory(owner)
        created = []
        names = []
        reserved = set()
        with self.submit_lock:
            directory.mkdir(parents=True, exist_ok=True)
            if directory.resolve() != directory:
                raise ValueError("The input directory must be inside this workspace.")
            try:
                for source in sources:
                    source_hash = sha256_file(source)
                    for number in range(1, 10001):
                        name = source.name if number == 1 else f"{source.stem} ({number}){source.suffix}"
                        if name.casefold() in reserved:
                            continue
                        target = directory / name
                        try:
                            os.link(source, target)
                            created.append(target)
                        except FileExistsError:
                            if target.is_symlink() or not target.is_file() or sha256_file(target) != source_hash:
                                continue
                        reserved.add(name.casefold())
                        names.append(name)
                        break
                    else:
                        raise HTTPException(409, "Choose a different filename.")
                details = request.model_copy(update={"files": names})
                return self.submit(details, owner, validated=True)
            except Exception:
                for target in created:
                    target.unlink(missing_ok=True)
                raise

    def submit(self, request: BatchRequest, owner: str = "", *, validated: bool = False) -> str:
        source_language, target = translation_languages(
            request.source_language,
            self.settings.default_target if request.target_language is None else request.target_language,
        )
        request_settings = {"target_language": target.casefold(), "files": request.files}
        if source_language != "auto":
            request_settings["source_language"] = source_language.casefold()
        request_body = json.dumps(request_settings)
        request_key = request.request_key
        if owner and request_key is not None:
            request_key = owner + ":" + request_key
        with self.submit_lock:
            if request_key is not None:
                previous = self.db.batch_by_key(request_key, owner)
                if previous is not None:
                    if previous["request_body"] != request_body:
                        raise HTTPException(409, "This request key was used with different settings.")
                    return previous["id"]
            names = self.inputs(owner) if request.files is None else request.files
            if not names or len(names) > self.settings.max_batch_size:
                raise ValueError(f"Choose 1 to {self.settings.max_batch_size} image files.")
            if len({name.casefold() for name in names}) != len(names):
                raise ValueError("Each filename must appear only once in a batch.")
            input_directory = self.settings.input_directory(owner)
            sources = []
            for name in names:
                if Path(name).name != name or any(char in name for char in "\\/:\0"):
                    raise ValueError("Use filenames from the input folder.")
                source = input_directory / name
                if (
                    not supported_image_name(name) or not source.is_file()
                    or source.is_symlink() or source.resolve().parent != input_directory.resolve()
                ):
                    raise ValueError(f"{name}: choose a JPG, JPEG, PNG, or WebP file in the input folder.")
                sources.append(source)
            if sum(source.stat().st_size for source in sources) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Choose images totaling up to 128 MB per batch.")
            if owner and not validated:
                for source in sources:
                    validate_image(source)

            batch_id = uuid4().hex
            staging = self.folder(".staging", owner) / batch_id
            staging.mkdir(parents=True)
            staged_inputs = []
            try:
                for source in sources:
                    snapshot = staging / source.name
                    copy_image_atomically(source, snapshot)
                    staged_inputs.append((snapshot.name, sha256_file(snapshot)))
                manifest_data = [target.casefold(), sorted(staged_inputs)]
                if source_language != "auto":
                    manifest_data.append(source_language.casefold())
                manifest = sha256(json.dumps(manifest_data, ensure_ascii=False).encode("utf-8")).hexdigest()
                duplicate = self.db.active_batch_for_manifest(manifest, owner)
                if duplicate is not None:
                    self.retry_missing_candidates(duplicate, staging)
                    if request_key is not None:
                        self.db.associate_request(request_key, duplicate, request_body)
                    for filename, _ in staged_inputs:
                        (staging / filename).unlink()
                    staging.rmdir()
                    return duplicate
                self.db.create_batch(
                    batch_id, target, request_key, request_body, staged_inputs, manifest,
                    source_language=source_language, owner=owner,
                    enforce_quota=bool(owner and owner != self.settings.admin_user_id),
                )
            except Exception:
                for snapshot in staging.iterdir():
                    snapshot.unlink()
                staging.rmdir()
                raise
            self.log.info("Created batch %s with %d images from %s to %s",
                          batch_id, len(names), source_language, target)
            return batch_id

    def retry_missing_candidates(self, batch_id: str, staged_inputs: Path) -> None:
        with self.review_lock:
            batch = self.db.snapshot(batch_id)
            if batch is None or batch["status"] != "needs_review":
                return
            missing = [
                image for image in batch["images"]
                if image["status"] == "needs_review"
                and (not image["output_path"] or not self.settings.artifact_path(image["output_path"]).exists())
            ]
            if missing:
                for image in missing:
                    name = image["filename"]
                    copy_image_atomically(staged_inputs / name, self.folder(".staging", batch["owner_id"]) / batch_id / name)
                self.db.requeue_missing_candidates(batch_id, [image["position"] for image in missing])
                self.log.info("Requeued %d missing review candidates for %s", len(missing), batch_id)

    @staticmethod
    def progress_fields(batch: dict, counts: dict) -> dict:
        counts = dict.fromkeys(("pending", "running", "needs_review", "succeeded", "reused", "failed", "already_target"), 0) | counts
        poll = bool(batch["cancel_requested"] and counts["running"]) or (
            batch["status"] in {"queued", "running"} and batch["provider_pause"] is None
        )
        pace = batch.pop("recent_pace", [])
        remaining = counts["pending"] + counts["running"]
        estimate = None
        if poll and remaining and pace and not batch["cancel_requested"]:
            low = pace[(len(pace) - 1) // 4] * remaining
            high = pace[(3 * len(pace)) // 4] * remaining
            estimate = [max(1, round(low * 0.8)), max(1, round(high * 1.2))]
        return {"counts": counts, "total": sum(counts.values()), "poll": poll, "estimated_seconds": estimate}

    def progress(self, batch_id: str) -> dict:
        batch = self.db.progress(batch_id, self.settings.admin_user_id)
        if batch is None:
            raise HTTPException(404, "Batch not found.")
        return batch | self.progress_fields(batch, batch["counts"])

    def snapshot(self, batch_id: str) -> dict:
        batch = self.db.snapshot(batch_id, self.settings.admin_user_id)
        if batch is None:
            raise HTTPException(404, "Batch not found.")
        counts = {}
        for item in batch["images"]:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
            if batch["artifacts_expired_at"]:
                item["output_path"] = None
            if item["output_path"]:
                artifact = self.settings.artifact_path(item["output_path"])
                item["output_path"] = Path(os.path.relpath(artifact, self.root)).as_posix()
            old_logs = self.root / "logs"
            for evidence in (item["evidence"], *(attempt["evidence"] for attempt in item["history"])):
                if "screenshots" in evidence:
                    evidence["screenshots"] = [
                        str(self.state / "logs" / Path(path).relative_to(old_logs))
                        if Path(path).is_relative_to(old_logs) else path
                        for path in evidence["screenshots"]
                    ]
        base = f"http://127.0.0.1:{self.settings.backend_port}/batches/{batch_id}"
        for item in batch["images"]:
            image_url = f"{base}/images/{item['position']}"
            if batch["artifacts_expired_at"]:
                continue
            if item["status"] == "needs_review":
                item["review"] = {
                    "original": f"{image_url}/original",
                    "candidate": f"{image_url}/candidate",
                    "submit": f"{image_url}/review",
                }
            elif item["error_code"] == "UNCHANGED_OUTPUT":
                item["review"] = {
                    "original": f"{image_url}/original", "submit": f"{image_url}/review",
                }
        batch.update(
            **self.progress_fields(batch, counts),
            links={
                "status": base,
                "pause": f"{base}/pause",
                "resume": f"{base}/resume",
                "report_json": f"{base}/report/json",
                "report_csv": f"{base}/report/csv",
                "zip": f"{base}/zip" if batch["status"] in _EXPORTABLE else None,
            },
        )
        return batch

    def recover_or_reuse(self, job: dict, source: Path, destination: Path) -> tuple[str, Path, dict] | None:
        old_folder = self.folder("output", job["owner_id"]) / job["batch_id"] / f"{job['position']:03d}"
        for folder in (destination, old_folder):
            for candidate in sorted(folder.glob("*")):
                if not supported_image_name(candidate.name) or not candidate.is_file():
                    continue
                try:
                    _, evidence = validate_translation_output(source, candidate)
                except ImageValidationError:
                    continue
                if folder == old_folder:
                    recovered = destination / candidate.name
                    copy_image_atomically(candidate, recovered)
                    candidate = recovered
                return "needs_review", candidate, {**evidence, "recovered_candidate": True}
        previous = self.db.cached_output(
            job["source_hash"], job["target_language"], job["source_language"], job["owner_id"]
        )
        if previous is None:
            return None
        cached_path = self.settings.artifact_path(previous["output_path"])
        try:
            if sha256_file(cached_path) != previous["output_hash"]:
                return None
            info, evidence = validate_translation_output(source, cached_path)
        except (ImageValidationError, FileNotFoundError):
            return None
        approved = previous["status"] in {"succeeded", "reused"}
        output_path = (old_folder if approved else destination) / output_image_name(source, info.format)
        copy_image_atomically(cached_path, output_path)
        return ("reused" if approved else "needs_review"), output_path, {
            **evidence, "reused_candidate": True,
        }

    async def process(self, job: dict, translate) -> None:
        batch_id = job["batch_id"]
        owner = job["owner_id"]
        source = self.folder(".staging", owner) / batch_id / job["filename"]
        position = f"{job['position']:03d}"
        destination = self.folder("review", owner) / batch_id / position
        debug_directory = self.folder("logs", owner) / batch_id / position / f"attempt-{job['attempts']:03d}"
        output_path = output_hash = message = code = None
        evidence = {"original_sha256": job["source_hash"]}
        retry_delay = 0
        try:
            if await asyncio.to_thread(sha256_file, source) != job["source_hash"]:
                raise ImageValidationError(f"{source.name}: the staged input no longer matches the batch.")
            await asyncio.to_thread(validate_image, source)
            existing = await asyncio.to_thread(self.recover_or_reuse, job, source, destination)
            if existing is None:
                result = await translate(
                    source, destination, job["target_language"], source_language=job["source_language"],
                    debug_directory=debug_directory,
                )
                if isinstance(result, TranslationResult):
                    artifact = result.output_path
                    evidence.update(result.evidence)
                else:
                    artifact = result
                _, comparison = await asyncio.to_thread(validate_translation_output, source, artifact)
                evidence.update(comparison)
                outcome = "needs_review"
            else:
                outcome, artifact, comparison = existing
                evidence.update(comparison)
            output_hash = evidence["output_sha256"]
            storage_root = self.state if artifact.is_relative_to(self.state) else self.root
            output_path = artifact.relative_to(storage_root).as_posix()
        except TranslationAccessError as error:
            outcome, message, code = "access", str(error), error.code
            evidence.update(error.evidence)
        except TranslationInterfaceError as error:
            outcome, message, code = "interface", str(error), error.code
            evidence.update(error.evidence)
        except TranslationRetryableError as error:
            can_retry = job["retries"] + 1 < self.settings.max_attempts
            outcome, message, code = ("retry" if can_retry else "failed"), str(error), error.code
            evidence.update(error.evidence)
            if can_retry:
                retry_delay = self.settings.retry_delay_seconds * (2 ** min(job["retries"], 8))
        except FileNotFoundError:
            outcome, message, code = "failed", f"{source.name}: a local image file is missing.", "FILE_MISSING"
        except (TranslationError, OutputValidationError) as error:
            outcome, message, code = "failed", str(error), error.code
            evidence.update(error.evidence)
        except ImageValidationError as error:
            outcome, message, code = "failed", str(error), "INVALID_INPUT"
        except Exception as error:
            self.log.exception("Batch %s stopped while processing %s", batch_id, source.name)
            outcome, message, code = "storage", f"Local processing stopped: {error}", "STORAGE_ERROR"
        if outcome == "failed" and source.is_file():
            try:
                await asyncio.to_thread(
                    copy_image_atomically, source, self.folder("failed", owner) / batch_id / source.name
                )
            except OSError:
                self.log.exception("Could not save failed input for batch %s", batch_id)
                outcome, message, code = (
                    "storage", "Could not copy the failed image to the failed folder.", "STORAGE_ERROR"
                )
        completed = await asyncio.to_thread(
            self.db.finish, job, outcome, message=message, output_path=output_path,
            output_hash=output_hash or evidence.get("output_sha256"), retry_delay=retry_delay,
            error_code=code, evidence=evidence,
        )
        self.log.info("Batch %s image %s attempt %d: %s %s",
                      batch_id, source.name, job["attempts"], outcome, message or "")
        if outcome in {"failed", "reused"}:
            self.release_source(source, completed)
        if completed:
            try:
                await asyncio.to_thread(self.export_completed_batch, batch_id)
            except (OSError, ValueError):
                self.log.exception("Could not export completed batch %s", batch_id)

    def release_source(self, source: Path, completed: bool) -> None:
        try:
            source.unlink(missing_ok=True)
            if completed and source.parent.is_dir() and not any(source.parent.iterdir()):
                source.parent.rmdir()
        except OSError:
            self.log.exception("Could not remove the staged copy for batch %s", source.parent.name)

    def review_image(self, batch_id: str, position: int) -> dict:
        batch = self.snapshot(batch_id)
        if batch["artifacts_expired_at"]:
            raise HTTPException(410, "The saved images for this batch have expired.")
        for item in batch["images"]:
            if item["position"] == position:
                return item
        raise HTTPException(404, "Image job not found.")

    def original_for_review(self, batch_id: str, item: dict, owner: str = "") -> Path:
        for folder in (self.folder(".staging", owner) / batch_id, self.folder("failed", owner) / batch_id,
                       self.settings.input_directory(owner)):
            source = folder / item["filename"]
            if source.is_file() and not source.is_symlink() and sha256_file(source) == item["original_sha256"]:
                return source
        raise HTTPException(409, "The recorded original is unavailable or has changed.")

    def candidate_for_review(self, item: dict) -> Path:
        if item["status"] != "needs_review" or not item["output_path"]:
            raise HTTPException(409, "This image has no candidate awaiting review.")
        candidate = self.root / item["output_path"]
        if not candidate.is_file() or sha256_file(candidate) != item["output_sha256"]:
            raise HTTPException(409, "The candidate image is missing or has changed.")
        return candidate

    def review(self, batch_id: str, position: int, request: ImageReview, owner: str = "") -> dict:
        with self.review_lock:
            item = self.review_image(batch_id, position)
            original = self.original_for_review(batch_id, item, owner)
            note = request.note.strip()
            candidate = None
            published = code = None
            if request.decision == "already_target":
                if item["status"] != "failed" or item["error_code"] != "UNCHANGED_OUTPUT":
                    raise HTTPException(409, "Only an unchanged result can be marked already in the target language.")
                outcome = "already_target"
                note = note or "Operator confirmed that the original is already in the target language."
            else:
                candidate = self.candidate_for_review(item)
                if request.decision == "approve":
                    try:
                        validate_translation_output(original, candidate)
                    except ImageValidationError as error:
                        raise HTTPException(409, str(error)) from error
                    published = self.folder("output", owner) / batch_id / f"{position:03d}" / candidate.name
                    if published != candidate:
                        copy_image_atomically(candidate, published)
                    outcome = "succeeded"
                    note = note or "Operator confirmed the translated text and layout."
                else:
                    outcome, code = "failed", "VISUAL_REVIEW_FAILED"
                    note = note or "Operator rejected the candidate after visual inspection."
                    copy_image_atomically(
                        candidate, self.folder("failed", owner) / batch_id / "candidates" / f"{position:03d}" / candidate.name
                    )
                    copy_image_atomically(original, self.folder("failed", owner) / batch_id / item["filename"])
            finished = self.db.review_job(
                batch_id, position, expected=item["status"], outcome=outcome, note=note,
                output_path=published.relative_to(self.root).as_posix() if published else None,
                error_code=code,
            )
            if candidate is not None and candidate != published:
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    self.log.exception("Could not remove the reviewed candidate for batch %s", batch_id)
            self.release_source(self.folder(".staging", owner) / batch_id / item["filename"], finished)
            if finished:
                try:
                    self.export_completed_batch(batch_id)
                except (OSError, ValueError):
                    self.log.exception("Could not export reviewed batch %s", batch_id)
            return self.snapshot(batch_id)

    async def work(self, translation_session) -> None:
        next_cleanup = 0.0
        async with translation_session(self.settings) as translate:
            while not self.stopping:
                self.wake.clear()
                if monotonic() >= next_cleanup:
                    try:
                        await asyncio.to_thread(self.clean_expired_artifacts)
                    except OSError:
                        self.log.exception("Could not finish the periodic retention cleanup.")
                    next_cleanup = monotonic() + 300
                job = await asyncio.to_thread(self.db.claim, self.settings.admin_user_id)
                if job is not None:
                    await self.process(job, translate)
                    continue
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=0.5)
                except TimeoutError:
                    pass

    def retry(self, batch_id: str, owner: str) -> dict:
        with self.review_lock:
            batch = self.snapshot(batch_id)
            if batch["artifacts_expired_at"] or batch["status"] not in {"failed", "needs_review", "completed_with_errors", "cancelled"}:
                raise HTTPException(409, "This batch cannot be retried.")
            items = [item for item in batch["images"] if item["status"] in {"failed", "cancelled"}]
            if not items:
                raise HTTPException(409, "This batch has no failed or cancelled images.")
            originals = [self.original_for_review(batch_id, item, owner) for item in items]
            for source in originals:
                staged = self.folder(".staging", owner) / batch_id / source.name
                if source != staged:
                    copy_image_atomically(source, staged)
            self.db.retry_batch(batch_id, [item["position"] for item in items])
            return self.snapshot(batch_id)

    def clean_expired_artifacts(self) -> None:
        cutoff = time() - self.settings.retention_days * 86400
        with self.submit_lock, self.review_lock, self.artifact_lock:
            expired = self.db.expire_artifacts(cutoff)
            for batch in expired:
                owner, batch_id = batch["owner_id"], batch["id"]
                if not re.fullmatch(r"[0-9a-f-]{36}", owner) or not re.fullmatch(r"[0-9a-f]{32}", batch_id):
                    continue
                try:
                    for kind in (".staging", "failed", "logs", "review", "output"):
                        directory = self.folder(kind, owner) / batch_id
                        if directory.is_dir() and directory.resolve() == directory:
                            rmtree(directory)
                    reports = self.folder("reports", owner)
                    if reports.resolve() == reports:
                        for kind in ("json", "csv", "zip", "png.zip", "approved.png.zip"):
                            (reports / f"{batch_id}.{kind}").unlink(missing_ok=True)
                    self.db.mark_cleaned(batch_id)
                except OSError:
                    self.log.exception("Could not clean artifacts for batch %s", batch_id)

            users = self.state / "users"
            if users.is_dir() and users.resolve() == users:
                for user in users.iterdir():
                    if not re.fullmatch(r"[0-9a-f-]{36}", user.name):
                        continue
                    directory = self.settings.input_directory(user.name)
                    if not directory.is_dir() or directory.resolve() != directory:
                        continue
                    retained = self.db.retained_inputs(user.name)
                    for file in directory.iterdir():
                        try:
                            if file.is_file() and not file.is_symlink() and file.name.casefold() not in retained and file.stat().st_mtime < cutoff:
                                file.unlink()
                        except OSError:
                            self.log.exception("Could not clean an expired input in %s", directory)

    def report_text(self, batch: dict, kind: str) -> str:
        if kind == "json":
            return json.dumps(batch, indent=2, ensure_ascii=False) + "\n"
        output = StringIO(newline="")
        fields = (
            "position", "filename", "status", "attempts", "processing_seconds", "output_path",
            "original_sha256", "output_sha256", "original_dimensions", "output_dimensions",
            "translation_seconds", "download_seconds", "error_code", "error", "review_note",
        )
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for image in batch["images"]:
            row = dict(image)
            details = image["evidence"]
            for key in ("original", "output"):
                info = details.get(f"{key}_image")
                row[f"{key}_dimensions"] = f"{info['width']}x{info['height']}" if info else None
            row["translation_seconds"] = details.get("translation_seconds")
            row["download_seconds"] = details.get("download_seconds")
            for key in ("filename", "error", "output_path", "review_note"):
                value = row[key]
                if value and value.lstrip().startswith(("=", "+", "-", "@")):
                    row[key] = "'" + value
            writer.writerow(row)
        return output.getvalue()

    def completed_file(self, batch: dict, kind: str) -> Path:
        path = self.folder("reports", batch["owner_id"]) / f"{batch['id']}.{kind}"
        with self.artifact_lock:
            batch = self.snapshot(batch["id"])
            if path.is_file() and path.stat().st_mtime >= batch["updated_at"]:
                return path
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as temporary:
                staged = Path(temporary.name)
            try:
                if kind == "zip":
                    used_names: set[str] = set()
                    with ZipFile(staged, mode="w") as archive:
                        for item in batch["images"]:
                            if item["status"] not in {"succeeded", "reused"} or not item["reviewed_at"]:
                                continue
                            image = self.root / item["output_path"]
                            if (item["original_sha256"] == item["output_sha256"] or
                                sha256_file(image) != item["output_sha256"]):
                                raise ValueError("An approved output failed its checksum check.")
                            name, counter = image.name, 1
                            while name.casefold() in used_names:
                                counter += 1
                                name = f"{image.stem}_{counter}{image.suffix}"
                            used_names.add(name.casefold())
                            archive.write(image, arcname=name)
                elif kind in {"png.zip", "approved.png.zip"}:
                    used_names = set()
                    with ZipFile(staged, mode="w") as archive:
                        for item in available_translations(batch["images"], approved_only=kind == "approved.png.zip"):
                            image = (self.root / item["output_path"]).resolve()
                            if not (image.is_relative_to(self.state / "review") or image.is_relative_to(self.root / "output")):
                                raise ValueError(f"Unexpected results path for {item['filename']}.")
                            if (item["original_sha256"] == item["output_sha256"] or
                                sha256_file(image) != item["output_sha256"]):
                                raise ValueError(f"{item['filename']} failed its checksum check.")
                            name = unique_png_name(item["filename"], used_names)
                            with archive.open(name, mode="w", force_zip64=True) as output:
                                save_png(image, output)
                else:
                    staged.write_bytes(self.report_text(batch, kind).encode(
                        "utf-8-sig" if kind == "csv" else "utf-8"
                    ))
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
        return path

    def export_completed_batch(self, batch_id: str) -> None:
        batch = self.snapshot(batch_id)
        for kind in ("json", "csv"):
            self.completed_file(batch, kind)
        if batch["status"] in _EXPORTABLE:
            self.completed_file(batch, "zip")


def create_app(settings: Settings = SETTINGS, translation_session=browser_session) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if settings.browser_engine == "chromium" and not settings.chrome_cdp:
            async with async_playwright() as playwright:
                async with await open_browser(playwright, settings, headless=settings.headless) as browser:
                    async with await browser.new_context(accept_downloads=True, locale="en-US") as context:
                        page = await context.new_page()
                        await page.set_content("<title>Worker ready</title>")
        service = BatchService(settings)
        settings.state_dir.mkdir(parents=True, exist_ok=True)
        if settings.state_dir.resolve() != settings.state_dir:
            raise ValueError("The translation state directory must be a local working directory.")
        with worker_lock(settings.state_dir / ".worker.lock"):
            handler = service.initialize()
            application.state.batch_service = service
            worker = asyncio.create_task(service.work(translation_session))
            try:
                yield
            finally:
                service.stopping = True
                service.wake.set()
                try:
                    await worker
                finally:
                    handler.close()

    application = FastAPI(title="Image Text Translate", version=API_VERSION, lifespan=lifespan)
    auth = Authenticator(settings)
    bearer = HTTPBearer(auto_error=False)

    def batches() -> BatchService:
        return application.state.batch_service

    def verify_token(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Identity:
        return auth.identity(credentials.credentials if credentials else None)

    def authorize(request: Request, identity: Annotated[Identity, Depends(verify_token)]) -> str:
        owner = identity.owner
        request.state.role = "local"
        if owner:
            db = batches().db
            if db.session_revoked(identity.session):
                raise HTTPException(401, "This session has ended. Sign in again.", {"WWW-Authenticate": "Bearer"})
            if owner == settings.admin_user_id:
                request.state.role = "admin"
            else:
                member = db.member(owner)
                if member is None or not member["enabled"]:
                    raise HTTPException(403, "Your account has no active workspace membership. Contact your administrator.")
                if identity.issued <= member["valid_after"]:
                    raise HTTPException(401, "This session has ended. Sign in again.", {"WWW-Authenticate": "Bearer"})
                db.remember_member_session(identity.session, owner)
                request.state.role = "member"
        batch_id = request.path_params.get("batch_id")
        if batch_id is not None and not batches().db.owns_batch(batch_id, owner):
            raise HTTPException(404, "Batch not found.")
        return owner

    Owner = Annotated[str, Depends(authorize)]
    private = APIRouter(dependencies=[Depends(authorize)])

    def require_admin(request: Request, owner: Owner) -> None:
        if not owner or request.state.role != "admin":
            raise HTTPException(403, "Administrator access is required.")

    @application.middleware("http")
    async def prevent_caching(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @application.get("/", include_in_schema=False)
    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    _SAFE_STEM = re.compile(r"[^\w\-]")
    _ALLOWED_UPLOAD_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
    active_uploads: set[str] = set()

    @asynccontextmanager
    async def uploaded_form(request: Request, owner: str, max_files: int):
        if not re.match(r"^multipart/form-data\s*;", request.headers.get("content-type", ""), re.I):
            raise HTTPException(400, "Choose image files to upload.")
        limit = MAX_UPLOAD_BYTES + 1024 * 1024
        declared = request.headers.get("content-length", "0")
        if not declared.isascii() or not declared.isdecimal():
            raise HTTPException(400, "Invalid upload size.")
        if len(declared) > 10 or int(declared) > limit:
            raise HTTPException(413, "Choose images totaling up to 128 MB per upload.")
        if owner in active_uploads or len(active_uploads) >= 2:
            raise HTTPException(429, "Uploads are busy. Try again shortly.", {"Retry-After": "3"})

        async def capped_stream():
            received = 0
            async for chunk in request.stream():
                received += len(chunk)
                if received > limit:
                    raise HTTPException(413, "Choose images totaling up to 128 MB per upload.")
                for offset in range(0, len(chunk), UPLOAD_CHUNK_BYTES):
                    yield chunk[offset : offset + UPLOAD_CHUNK_BYTES]
            if not parser.finished:
                raise HTTPException(422, "The upload ended before all files arrived. Try again.")

        active_uploads.add(owner)
        try:
            parser = UploadParser(request.headers, capped_stream(), max_files=max_files, max_fields=2, max_part_size=4096)
            try:
                form = await parser.parse()
            except MultiPartException as error:
                raise HTTPException(422, error.message) from error
            try:
                yield form
            finally:
                await form.close()
        finally:
            active_uploads.remove(owner)

    @private.get("/session")
    def session(request: Request, owner: Owner) -> dict:
        return {"mode": settings.auth_mode, "owner_id": owner, "role": request.state.role}

    @application.post("/session/register")
    def register_member(
        request: Request, identity: Annotated[Identity, Depends(verify_token)],
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> dict:
        if not settings.self_registration or not identity.owner or credentials is None:
            raise HTTPException(403, "Contact your administrator to join this workspace.")
        owner = identity.owner
        db = batches().db
        if db.session_revoked(identity.session):
            raise HTTPException(401, "This session has ended. Sign in again.", {"WWW-Authenticate": "Bearer"})
        if owner != settings.admin_user_id and db.member(owner) is None:
            email = auth.confirmed_email(credentials.credentials, owner)
            try:
                db.add_member(owner, email, settings.default_monthly_quota, settings.member_capacity, idempotent=True)
            except MemberLimitError as error:
                raise HTTPException(409, str(error)) from error
            except IntegrityError as error:
                raise HTTPException(409, "This email is already on the member list. Contact your administrator.") from error
        return session(request, authorize(request, identity))

    @application.post("/session/logout", status_code=204)
    def logout(identity: Annotated[Identity, Depends(verify_token)]) -> Response:
        if identity.owner:
            batches().db.revoke_session(identity.session, identity.owner)
        return Response(status_code=204)

    @private.post("/upload", openapi_extra={"requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": {"type": "object", "required": ["file"],
                                             "properties": {"file": {"type": "string", "format": "binary"}}}},
    }}})
    async def upload_image(request: Request, owner: Owner) -> dict:
        """Save an uploaded image to the caller's input directory."""
        async with uploaded_form(request, owner, 1) as form:
            file = form.get("file")
            if not isinstance(file, UploadFile) or not file.size:
                raise HTTPException(422, "Choose a nonempty JPG, JPEG, PNG, or WebP image.")
            if file.size > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Choose an image up to 128 MB.")
            return await run_in_threadpool(save_input, owner, file)

    def save_input(owner: str, file: UploadFile) -> dict:
        original = file.filename or "image"
        suffix = Path(original).suffix.lower()
        if suffix not in _ALLOWED_UPLOAD_SUFFIXES:
            raise HTTPException(422, f"Unsupported file type '{suffix}'. Use JPG, JPEG, PNG, or WebP.")
        # Sanitize: strip unsafe characters from stem, keep extension
        raw_stem = Path(original).stem
        stem = _SAFE_STEM.sub("_", raw_stem)
        stem = re.sub(r"_+", "_", stem).strip("_") or "image"
        input_dir = settings.input_directory(owner)
        input_dir.mkdir(parents=True, exist_ok=True)
        if input_dir.resolve() != input_dir:
            raise HTTPException(409, "The input directory is unavailable.")
        temporary = NamedTemporaryFile(dir=input_dir, prefix=".", suffix=".part", delete=False)
        staged = Path(temporary.name)
        try:
            with temporary:
                copyfileobj(file.file, temporary, UPLOAD_CHUNK_BYTES)
            info = validate_image(staged, require_matching_extension=False)
            if output_image_name(Path(original), info.format).lower() != Path(original).name.lower():
                raise HTTPException(422, "The image format must match its filename extension.")
            with batches().submit_lock:
                for counter in range(10000):
                    name = f"{stem}_{counter}{suffix}" if counter else f"{stem}{suffix}"
                    try:
                        os.link(staged, input_dir / name)
                    except FileExistsError:
                        continue
                    return {"filename": name, "original": original, "size": file.size}
        except ImageValidationError as error:
            raise HTTPException(422, "The uploaded file is not a supported image.") from error
        finally:
            staged.unlink(missing_ok=True)
        raise HTTPException(409, "Choose a different filename.")

    @private.get("/inputs")
    def list_inputs(owner: Owner) -> dict:
        result = {"files": batches().inputs(owner), "max_batch_size": settings.max_batch_size}
        if owner:
            result["owner_id"] = owner
            if owner != settings.admin_user_id:
                try:
                    result["remaining_images"] = batches().db.remaining_images(owner)
                except MemberLimitError as error:
                    raise HTTPException(403, str(error)) from error
        return result

    @private.post("/batches", status_code=status.HTTP_202_ACCEPTED)
    async def submit_batch(request: BatchRequest, owner: Owner) -> dict:
        return await enqueue(owner, request)

    @private.post("/uploads/check")
    def check_uploads(request: UploadCheck, owner: Owner) -> dict:
        return {"submitted": list(batches().db.submitted_images(
            request.hashes, request.source_language, request.target_language, owner))}

    @private.post("/batches/upload", status_code=status.HTTP_202_ACCEPTED)
    async def upload_batch(request: Request, owner: Owner) -> dict:
        async with uploaded_form(request, owner, settings.max_batch_size) as form:
            files = form.getlist("files")
            if not files or any(not isinstance(file, UploadFile) or not file.size for file in files):
                raise HTTPException(422, "Choose nonempty JPG, JPEG, PNG, or WebP images.")
            if sum(file.size for file in files) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Choose images totaling up to 128 MB per upload.")
            try:
                details = BatchRequest(source_language=form.get("source_language", "auto"),
                                       target_language=form.get("target_language"))
            except ValueError as error:
                raise HTTPException(422, "Choose valid source and target languages.") from error
            return await enqueue(owner, details, files, resume=request.headers.get("X-Resume-Folder") == "1")

    async def enqueue(owner: str, request: BatchRequest, files: list[UploadFile] | None = None, *, resume: bool = False) -> dict:
        service = batches()
        try:
            if files is None:
                batch_id = await run_in_threadpool(service.submit, request, owner)
            else:
                batch_id = await run_in_threadpool(service.submit_upload, files, request, owner, resume)
        except MemberLimitError as error:
            raise HTTPException(429, str(error)) from error
        except (ValueError, ImageValidationError) as error:
            raise HTTPException(422, str(error)) from error
        except OSError as error:
            service.log.exception("Could not prepare batch")
            raise HTTPException(409, "Could not make local copies of the input files.") from error
        service.wake.set()
        return await asyncio.to_thread(service.snapshot, batch_id)

    @private.get("/review-inbox")
    def review_inbox(owner: Owner, cursor: str | None = Query(None, pattern=r"^[a-f0-9]{32}:[0-9]{1,4}$")) -> dict:
        return batches().db.review_inbox(owner, cursor)

    @private.get("/monthly-usage")
    def monthly_usage(owner: Owner) -> dict:
        return batches().db.monthly_usage(owner)

    @private.get("/language-presets")
    def language_presets(owner: Owner) -> list[dict]:
        return batches().db.presets(owner)

    @private.post("/language-presets")
    def update_preset(request: LanguagePreset, owner: Owner) -> list[dict]:
        try:
            source, target = translation_languages(request.source, request.target)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        batches().db.update_preset(owner, source, target, request.action == "remove")
        return batches().db.presets(owner)

    @private.get("/batches")
    def list_batches(
        owner: Owner,
        limit: int = Query(default=25, ge=1, le=100),
        before: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$"),
        q: str = Query(default="", max_length=255),
    ) -> list[dict]:
        return batches().db.list_batches(limit, before, owner, q)

    @private.get("/batches/{batch_id}")
    def get_batch(batch_id: str) -> dict:
        return batches().snapshot(batch_id)

    @private.get("/batches/{batch_id}/progress")
    def get_batch_progress(batch_id: str) -> dict:
        return batches().progress(batch_id)

    async def change_pause(batch_id: str, paused: bool) -> dict:
        service = batches()
        await asyncio.to_thread(service.db.set_pause, batch_id, paused)
        snapshot = await asyncio.to_thread(service.snapshot, batch_id)
        service.wake.set()
        return snapshot

    @private.post("/batches/{batch_id}/pause")
    async def pause_batch(batch_id: str) -> dict:
        return await change_pause(batch_id, True)

    @private.post("/batches/{batch_id}/resume")
    async def resume_batch(batch_id: str) -> dict:
        return await change_pause(batch_id, False)

    @private.post("/batches/{batch_id}/cancel")
    def cancel_batch(batch_id: str) -> dict:
        service = batches()
        try:
            service.db.cancel_batch(batch_id)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return service.snapshot(batch_id)

    @private.post("/batches/{batch_id}/retry")
    async def retry_batch(batch_id: str, owner: Owner) -> dict:
        service = batches()
        try:
            batch = await asyncio.to_thread(service.retry, batch_id, owner)
        except (ValueError, OSError) as error:
            raise HTTPException(409, "Could not restore the batch for retry.") from error
        service.wake.set()
        return batch

    @private.delete("/batches/{batch_id}/images/{position}/result")
    def remove_result(batch_id: str, position: int, owner: Owner) -> dict:
        service = batches()
        with service.review_lock, service.artifact_lock:
            item = service.review_image(batch_id, position)
            if item["status"] == "removed":
                return service.snapshot(batch_id)
            if item["status"] not in {"needs_review", "succeeded", "reused"} or not item["output_path"]:
                raise HTTPException(409, "This image has no translated result to remove.")
            path = (service.root / item["output_path"]).resolve()
            folders = [service.folder(kind, owner) / batch_id / f"{position:03d}" for kind in ("review", "output")]
            if path.parent not in folders:
                raise HTTPException(409, "The stored result path is invalid.")
            for suffix in ("png.zip", "approved.png.zip", "zip", "json", "csv"):
                (service.folder("reports", owner) / f"{batch_id}.{suffix}").unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            service.db.review_job(batch_id, position, expected=item["status"], outcome="removed",
                                  note="Translated result removed by user.", output_path=None, error_code=None)
            return service.snapshot(batch_id)

    @private.get("/batches/{batch_id}/images/{position}/original")
    def get_review_original(batch_id: str, position: int, owner: Owner) -> FileResponse:
        service = batches()
        item = service.review_image(batch_id, position)
        return FileResponse(service.original_for_review(batch_id, item, owner))

    @private.get("/batches/{batch_id}/images/{position}/candidate")
    def get_review_candidate(batch_id: str, position: int) -> FileResponse:
        service = batches()
        item = service.review_image(batch_id, position)
        return FileResponse(service.candidate_for_review(item))

    @private.get("/batches/{batch_id}/images/{position}/result")
    def get_result(batch_id: str, position: int, owner: Owner) -> FileResponse:
        service = batches()
        item = service.review_image(batch_id, position)
        if item["status"] not in {"succeeded", "reused"} or not item["output_path"]:
            raise HTTPException(404, "Image result unavailable.")
        path = (service.root / item["output_path"]).resolve()
        if not path.is_relative_to(service.folder("output", owner) / batch_id) or not path.is_file():
            raise HTTPException(404, "Image result unavailable.")
        return FileResponse(path, headers={"Cache-Control": "private, no-store"})

    @private.post("/batches/{batch_id}/images/{position}/review")
    def review_image(batch_id: str, position: int, review: ImageReview, owner: Owner) -> dict:
        return batches().review(batch_id, position, review, owner)

    @private.get("/batches/{batch_id}/report/{kind}", response_model=None)
    def download_report(batch_id: str, kind: Literal["json", "csv"]):
        service = batches()
        batch = service.snapshot(batch_id)
        mime_type = "application/json" if kind == "json" else "text/csv"
        if batch["status"] in _FINISHED and not batch["artifacts_expired_at"]:
            path = service.completed_file(batch, kind)
            return FileResponse(path, media_type=mime_type, filename=path.name)
        return Response(
            service.report_text(batch, kind), media_type=mime_type,
            headers={"Content-Disposition": f'attachment; filename="{batch_id}.{kind}"'},
        )

    @private.get("/batches/{batch_id}/zip")
    def download_zip(batch_id: str) -> FileResponse:
        service = batches()
        batch = service.snapshot(batch_id)
        if batch["artifacts_expired_at"]:
            raise HTTPException(410, "The saved images for this batch have expired.")
        if batch["status"] not in _EXPORTABLE:
            raise HTTPException(409, "The ZIP requires a finished batch with approved images.")
        try:
            path = service.completed_file(batch, "zip")
        except FileNotFoundError as error:
            raise HTTPException(409, "A translated image is missing from the output folder.") from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return FileResponse(path, media_type="application/zip", filename=path.name)

    @private.get("/batches/{batch_id}/png-zip", response_model=None)
    def download_translated_pngs(batch_id: str, prepare: bool = False, approved_only: bool = False) -> Response:
        service = batches()
        if not service.png_export_slot.acquire(blocking=False):
            raise HTTPException(429, "A PNG archive is being prepared. Try again shortly.", {"Retry-After": "5"})
        try:
            with service.review_lock:
                batch = service.snapshot(batch_id)
                if batch["artifacts_expired_at"]:
                    raise HTTPException(410, "The saved images for this batch have expired.")
                if batch["poll"] or batch["counts"]["running"]:
                    raise HTTPException(409, "Wait for the current translation to finish before downloading.")
                if not available_translations(batch["images"], approved_only=approved_only):
                    if approved_only:
                        raise HTTPException(409, "This batch has no approved images to download.")
                    raise HTTPException(409, "This batch has no translated images to download.")
                try:
                    path = service.completed_file(batch, "approved.png.zip" if approved_only else "png.zip")
                except OSError as error:
                    raise HTTPException(409, "A translated image is unavailable or the archive could not be written.") from error
                except ValueError as error:
                    raise HTTPException(409, str(error)) from error
        finally:
            service.png_export_slot.release()
        if prepare:
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        prefix = "approved" if approved_only else "translated"
        return FileResponse(path, media_type="application/zip", filename=f"{prefix}-{batch_id}.zip")

    application.include_router(private)
    application.include_router(member_router(settings, lambda: batches().db, require_admin))
    return application


app = create_app()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=BACKEND_PORT)
