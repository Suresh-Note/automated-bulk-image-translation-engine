"""Verify the n8n graph and the Python batch API with a local translator fixture."""

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from httpx import ASGITransport, AsyncClient
from PIL import Image
from starlette.datastructures import UploadFile

from backend.config import Settings
from backend.database import Database
from backend.export_png import export_batch
from backend.main import BatchRequest, BatchService, create_app
from backend.translator import TranslationAccessError, TranslationError, TranslationRetryableError
from backend.utils import output_image_name, sha256_file


def test_workflow_submits_and_polls_the_local_api():
    path = Path(__file__).resolve().parents[1] / "workflows" / "image_translation.json"
    workflow = json.loads(path.read_bytes())
    nodes = {node["name"]: node for node in workflow["nodes"]}
    connections = workflow["connections"]
    settings = {
        field["name"]: field["value"]
        for field in nodes["Edit Fields"]["parameters"]["assignments"]["assignments"]
    }

    assert workflow["active"] is False
    assert settings["notification_url"] == ""
    for name, method, path in (
        ("HTTP Request", "GET", "/health"),
        ("HTTP Request1", "GET", "/inputs"),
        ("HTTP Request2", "POST", "/batches"),
    ):
        parameters = nodes[name]["parameters"]
        endpoint = urlsplit(parameters["url"])
        assert parameters.get("method", "GET") == method
        assert (endpoint.scheme, endpoint.hostname, endpoint.path) == ("http", "127.0.0.1", path)

    assert "ad_1.jpg" in settings["files"]
    assert settings["process_all_inputs"] is False
    assert settings["available_files"] == "={{ $json.files }}"
    assert settings["source_language"] == "auto"
    assert settings["target_language"] == "en"
    assert "$execution.id" in settings["request_key"]
    assert "$now.toMillis()" in settings["poll_started_ms"]
    body = nodes["HTTP Request2"]["parameters"]["jsonBody"]
    assert "$json.request_key" in body and "$json.source_language" in body
    assert "$json.process_all_inputs ? $json.available_files : $json.files" in body
    progress_url = nodes["HTTP Request3"]["parameters"]["url"]
    assert "HTTP Request2" in progress_url and "links.status" in progress_url
    assert connections["If"]["main"][0][0]["node"] == "Wait"
    assert connections["If"]["main"][1][0]["node"] == "Edit Fields1"
    poll = nodes["If"]["parameters"]["conditions"]["conditions"][0]["leftValue"]
    assert "$json.poll" in poll and "poll_started_ms" in poll and "$json.total" in poll
    results = {
        item["name"]: item["value"]
        for item in nodes["Edit Fields1"]["parameters"]["assignments"]["assignments"]
    }
    assert results["batch_id"] == "={{ $json.id }}"
    assert "timed_out" in results["status"]
    assert results["zip_url"].startswith("={{")
    assert "candidate_url" in results["image_results"]
    assert connections["Edit Fields1"]["main"][0][0]["node"] == "Notify on completion?"
    notify, skip = connections["Notify on completion?"]["main"]
    assert notify[0]["node"] == "Send completion notification"
    assert skip[0]["node"] == "Batch needs attention"
    assert connections["Continue with batch summary"]["main"][0][0]["node"] == "Batch needs attention"
    failure_check = nodes["Batch needs attention"]["parameters"]["conditions"]["conditions"][0]["leftValue"]
    assert "$json.failed > 0" in failure_check and "needs_review" in failure_check
    assert connections["Batch needs attention"]["main"][1] == []
    error_node = connections["Batch needs attention"]["main"][0][0]["node"]
    assert nodes[error_node]["type"] == "n8n-nodes-base.stopAndError"


def write_image(path: Path, color: str, image_format: str = "PNG") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", (24, 18), color) as image:
        image.save(path, format=image_format)
    return path


def test_resume_folder_skips_accepted_images_on_repeated_submission(tmp_path):
    service = BatchService(Settings(data_dir=tmp_path / "data"))
    service.initialize().close()
    request = BatchRequest(target_language="en")

    def upload(colors):
        files = []
        for color in colors:
            stream = BytesIO()
            Image.new("RGB", (12, 12), color).save(stream, "PNG")
            stream.seek(0)
            files.append(UploadFile(stream, filename=color + ".png"))
        return service.submit_upload(files, request, "", resume=True)

    first = upload(["red"])
    assert upload(["red"]) == first
    second = upload(["red", "blue"])
    assert first != second
    assert [row["filename"] for row in service.snapshot(second)["images"]] == ["blue.png"]


@asynccontextmanager
async def client_for(settings, translate):
    @asynccontextmanager
    async def session(_settings):
        async def local_translation(source, destination, target, **_options):
            return await translate(source, destination, target)

        yield local_translation

    app = create_app(settings, session)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            yield client


async def wait_for_status(client, batch_id, expected):
    async with asyncio.timeout(10):
        while True:
            response = await client.get(f"/batches/{batch_id}")
            assert response.status_code == 200
            if response.json()["status"] == expected:
                return response.json()
            await asyncio.sleep(0.02)


async def approve_pending(client, batch_id):
    batch = await wait_for_status(client, batch_id, "needs_review")
    for item in batch["images"]:
        if item["status"] == "needs_review":
            response = await client.post(item["review"]["submit"], json={"decision": "approve"})
            assert response.status_code == 200, response.text
            batch = response.json()
    return batch


def test_batch_preserves_outputs_retries_and_reuses_duplicates(tmp_path):
    settings = Settings(data_dir=tmp_path, max_attempts=2, retry_delay_seconds=0)
    first = write_image(tmp_path / "input" / "a.jpeg", "red", "JPEG")
    duplicate = tmp_path / "input" / "b.jpg"
    duplicate.write_bytes(first.read_bytes())
    bad = tmp_path / "input" / "bad.png"
    bad.write_bytes(b"not an image")
    write_image(tmp_path / "input" / "retry.png", "blue")
    calls = []

    async def translate(source, output_dir, target):
        calls.append((source.name, target))
        if source.name == "retry.png" and calls.count(("retry.png", "en")) == 1:
            raise TranslationRetryableError("Temporary test error.")
        return write_image(output_dir / output_image_name(source, "PNG"), "green")

    async def run():
        async with client_for(settings, translate) as client:
            assert (await client.post("/batches", json={"files": ["../a.jpeg"]})).status_code == 422
            assert (await client.post("/batches", json={"files": []})).status_code == 422
            assert (await client.post("/batches", json={"target_language": ""})).status_code == 422
            response = await client.post("/batches", json={"request_key": "test-1"})
            assert response.status_code == 202
            batch_id = response.json()["id"]
            duplicate_request = await client.post("/batches", json={"request_key": "test-1"})
            assert duplicate_request.json()["id"] == batch_id
            changed_request = await client.post(
                "/batches", json={"request_key": "test-1", "target_language": "fr"}
            )
            assert changed_request.status_code == 409

            awaiting = await wait_for_status(client, batch_id, "needs_review")
            assert awaiting["counts"]["needs_review"] == 3
            assert awaiting["counts"]["succeeded"] == 0
            assert (await client.get(f"/batches/{batch_id}/zip")).status_code == 409
            image = awaiting["images"][0]
            assert (await client.get(image["review"]["original"])).content == first.read_bytes()
            assert (await client.get(image["review"]["candidate"])).status_code == 200
            png_zip = await client.get(f"/batches/{batch_id}/png-zip")
            assert png_zip.status_code == 200
            with ZipFile(BytesIO(png_zip.content)) as archive:
                assert archive.namelist() == ["a.png", "b.png", "retry.png"]
            approved_url = f"/batches/{batch_id}/png-zip?approved_only=true"
            assert (await client.get(approved_url)).status_code == 409
            decision = await client.post(image["review"]["submit"], json={"decision": "approve"})
            assert decision.status_code == 200
            with ZipFile(BytesIO((await client.get(approved_url)).content)) as archive:
                assert archive.namelist() == ["a.png"]
                assert archive.read("a.png").startswith(b"\x89PNG")
            batch = await approve_pending(client, batch_id)
            with ZipFile(BytesIO((await client.get(approved_url)).content)) as archive:
                assert archive.namelist() == ["a.png", "b.png", "retry.png"]
            assert batch["status"] == "completed_with_errors"
            assert batch["counts"] == {
                "pending": 0, "running": 0, "needs_review": 0,
                "succeeded": 3, "reused": 0, "failed": 1, "already_target": 0,
            }
            assert batch["poll"] is False
            assert calls == [("a.jpeg", "en"), ("retry.png", "en"), ("retry.png", "en")]
            retry = next(item for item in batch["images"] if item["filename"] == "retry.png")
            assert [attempt["outcome"] for attempt in retry["history"]] == ["retry", "needs_review"]
            assert (settings.state_dir / "failed" / batch_id / bad.name).read_bytes() == bad.read_bytes()

            archive_response = await client.get(f"/batches/{batch_id}/zip")
            assert archive_response.status_code == 200
            with ZipFile(BytesIO(archive_response.content)) as archive:
                assert archive.namelist() == ["a.png", "b.png", "retry.png"]
                assert archive.testzip() is None
            csv_report = await client.get(f"/batches/{batch_id}/report/csv")
            assert "a.jpeg,succeeded" in csv_report.text
            json_report = await client.get(f"/batches/{batch_id}/report/json")
            assert json_report.json()["counts"] == batch["counts"]
            assert (await client.get("/batches")).json()[0]["id"] == batch_id
            assert not (settings.state_dir / ".staging" / batch_id).exists()

    asyncio.run(run())


def test_mixed_batch_keeps_unchanged_no_text_and_rejected_images_out_of_downloads(tmp_path):
    settings = Settings(data_dir=tmp_path)
    for name, color in (("unchanged", "blue"), ("no-text", "white"), ("partial", "yellow"), ("good", "red")):
        write_image(tmp_path / "input" / f"{name}.png", color)

    async def translate(source, destination, _target):
        if source.stem == "no-text":
            raise TranslationError("Could not detect text.", code="NO_TEXT_DETECTED")
        if source.stem == "unchanged":
            return write_image(destination / source.name, "blue")
        return write_image(destination / source.name, "green")

    async def run():
        async with client_for(settings, translate) as client:
            response = await client.post("/batches", json={
                "files": ["unchanged.png", "no-text.png", "partial.png", "good.png"],
            })
            assert response.status_code == 202
            batch_id = response.json()["id"]
            url = f"/batches/{batch_id}"
            batch = await wait_for_status(client, batch_id, "needs_review")
            images = {item["filename"]: item for item in batch["images"]}
            assert images["unchanged.png"]["error_code"] == "UNCHANGED_OUTPUT"
            assert images["no-text.png"]["error_code"] == "NO_TEXT_DETECTED"
            assert batch["counts"]["needs_review"] == 2
            assert (await client.get(url + "/png-zip?approved_only=true")).status_code == 409

            async def png_names(approved_only=False):
                response = await client.get(url + "/png-zip", params={"approved_only": approved_only})
                assert response.status_code == 200
                with ZipFile(BytesIO(response.content)) as archive:
                    return sorted(archive.namelist())

            assert await png_names() == ["good.png", "partial.png"]
            for name, decision in (("good.png", "approve"), ("partial.png", "reject")):
                reviewed = await client.post(images[name]["review"]["submit"], json={"decision": decision})
                assert reviewed.status_code == 200
                assert await png_names(approved_only=True) == ["good.png"]
            saved = (await client.get(url)).json()
            assert saved["status"] == "completed_with_errors"
            assert saved["counts"]["failed"] == 3 and saved["counts"]["succeeded"] == 1
            assert await png_names() == ["good.png"]

    asyncio.run(run())


def test_png_download_supports_100_ready_images_and_unique_names(tmp_path):
    settings = Settings(data_dir=tmp_path)
    write_image(tmp_path / "input" / "poster.jpeg", "red", "JPEG")
    write_image(tmp_path / "input" / "poster.png", "red")
    for index in range(98):
        write_image(tmp_path / "input" / f"image-{index:03d}.png", "red")

    async def translate(source, destination, _target):
        image_format = "JPEG" if source.suffix == ".jpeg" else "PNG"
        return write_image(destination / source.name, "blue", image_format)

    async def run():
        async with client_for(settings, translate) as client:
            batch_id = (await client.post("/batches", json={})).json()["id"]
            batch = await wait_for_status(client, batch_id, "needs_review")
            assert batch["counts"]["needs_review"] == 100
            url = f"/batches/{batch_id}/png-zip"
            assert (await client.get(url + "?prepare=true")).status_code == 204
            response = await client.get(url)
            assert response.status_code == 200
            with ZipFile(BytesIO(response.content)) as archive:
                names = archive.namelist()
                assert len(names) == len(set(names)) == 100
                assert "poster.png" in names and "poster_2.png" in names
                for name in names:
                    assert name.endswith(".png")
                    with Image.open(BytesIO(archive.read(name))) as image:
                        assert image.format == "PNG"

    asyncio.run(run())


def test_provider_pause_blocks_other_jobs_and_resumes_after_restart(tmp_path):
    settings = Settings(data_dir=tmp_path)
    first = write_image(tmp_path / "input" / "first.png", "red")
    saved_bytes = first.read_bytes()
    write_image(tmp_path / "input" / "second.png", "blue")
    calls = []

    async def turn_one(source, _output_dir, _target):
        calls.append(source.name)
        raise TranslationAccessError("Google Translate restricted access (HTTP 429).")

    async def turn_two(source, output_dir, _target):
        calls.append(source.name)
        if source.name == "first.png":
            assert source.read_bytes() == saved_bytes
        return write_image(output_dir / source.name, "green")

    async def run():
        async with client_for(settings, turn_one) as client:
            response = await client.post("/batches", json={"files": ["first.png"]})
            batch_id = response.json()["id"]
            paused = await wait_for_status(client, batch_id, "paused")
            assert paused["pause_kind"] == "provider"
            assert paused["poll"] is False
            queued = (await client.post("/batches", json={"files": ["second.png"]})).json()
            assert queued["status"] == "queued"
            assert queued["poll"] is False
            assert queued["provider_pause"]["id"] == batch_id
            assert calls == ["first.png"]

        first.write_bytes(b"the original changed on disk")
        async with client_for(settings, turn_two) as client:
            assert (await client.get(f"/batches/{batch_id}")).json()["status"] == "paused"
            assert (await client.get(f"/batches/{batch_id}/report/json")).status_code == 200
            assert (await client.get(f"/batches/{batch_id}/zip")).status_code == 409
            await client.post(f"/batches/{batch_id}/resume")
            completed = await approve_pending(client, batch_id)
            await approve_pending(client, queued["id"])
            assert calls == ["first.png", "first.png", "second.png"]
            assert completed["counts"]["succeeded"] == 1
            assert [attempt["outcome"] for attempt in completed["images"][0]["history"]] == [
                "access", "needs_review",
            ]

    asyncio.run(run())


def test_restart_recovers_a_file_saved_before_the_database_commit(tmp_path):
    settings = Settings(data_dir=tmp_path)
    service = BatchService(settings)
    handler = service.initialize()
    try:
        write_image(tmp_path / "input" / "poster.png", "red")
        batch_id = service.submit(BatchRequest())
        service.db.claim()
        saved = write_image(tmp_path / "output" / batch_id / "001" / "poster.png", "green")
    finally:
        handler.close()

    calls = []

    async def translate(source, _output_dir, _target):
        calls.append(source)
        raise AssertionError("A completed download should be recovered.")

    async def run():
        async with client_for(settings, translate) as client:
            batch = await approve_pending(client, batch_id)
            assert batch["counts"]["succeeded"] == 1
            image = batch["images"][0]
            assert tmp_path / image["output_path"] == saved
            assert [attempt["outcome"] for attempt in image["history"]] == ["interrupted", "needs_review"]
            assert calls == []

    asyncio.run(run())


def test_batch_size_limit_and_language_specific_deduplication(tmp_path):
    settings = Settings(data_dir=tmp_path, max_batch_size=1)
    first = write_image(tmp_path / "input" / "first.png", "red")
    (first.parent / "second.png").write_bytes(first.read_bytes())
    targets = []

    async def translate(source, output_dir, target):
        targets.append(target)
        return write_image(output_dir / source.name, "green")

    async def run():
        async with client_for(settings, translate) as client:
            assert (await client.post("/batches", json={})).status_code == 422
            for target, expected in (("en", "succeeded"), ("fr", "succeeded"), ("en", "reused")):
                response = await client.post(
                    "/batches", json={"files": ["first.png"], "target_language": target}
                )
                batch_id = response.json()["id"]
                batch = (
                    await wait_for_status(client, batch_id, "completed") if expected == "reused"
                    else await approve_pending(client, batch_id)
                )
                assert batch["counts"][expected] == 1
            assert targets == ["en", "fr"]

    asyncio.run(run())


def test_operator_pause_waits_for_the_current_image(tmp_path):
    settings = Settings(data_dir=tmp_path)
    write_image(tmp_path / "input" / "first.png", "red")
    write_image(tmp_path / "input" / "second.png", "blue")

    async def run():
        first_started = asyncio.Event()
        finish_first = asyncio.Event()

        async def translate(source, output_dir, _target):
            if source.name == "first.png":
                first_started.set()
                await finish_first.wait()
            return write_image(output_dir / source.name, "green")

        async with client_for(settings, translate) as client:
            try:
                result = await client.post("/batches", json={})
                batch_id = result.json()["id"]
                await asyncio.wait_for(first_started.wait(), timeout=5)
                paused = await client.post(f"/batches/{batch_id}/pause")
                assert paused.json()["status"] == "paused"
                finish_first.set()
                async with asyncio.timeout(5):
                    while True:
                        batch = (await client.get(f"/batches/{batch_id}")).json()
                        if batch["counts"]["needs_review"] == 1:
                            break
                        await asyncio.sleep(0.02)
                assert batch["status"] == "paused"
                assert batch["counts"]["pending"] == 1
                await client.post(f"/batches/{batch_id}/resume")
                completed = await approve_pending(client, batch_id)
                assert completed["counts"]["succeeded"] == 2
            finally:
                finish_first.set()

    asyncio.run(run())


def test_old_unchanged_success_is_reclassified_and_old_zip_is_retired(tmp_path):
    settings = Settings(data_dir=tmp_path)
    service = BatchService(settings)
    handler = service.initialize()
    try:
        source = write_image(tmp_path / "input" / "poster.png", "red")
        batch_id = service.submit(BatchRequest())
        job = service.db.claim()
        saved = write_image(tmp_path / "output" / batch_id / "001" / source.name, "red")
        service.db.finish(
            job, "succeeded", output_path=saved.relative_to(tmp_path).as_posix(),
            output_hash=sha256_file(saved),
        )
        old_zip = settings.state_dir / "reports" / f"{batch_id}.zip"
        with ZipFile(old_zip, "w") as archive:
            archive.write(saved, arcname=source.name)
    finally:
        handler.close()

    async def translate(*_):
        raise AssertionError("The historical audit must stay local.")

    async def run():
        async with client_for(settings, translate) as client:
            batch = (await client.get(f"/batches/{batch_id}")).json()
            assert batch["status"] == "failed"
            assert batch["images"][0]["error_code"] == "UNCHANGED_OUTPUT"
            assert batch["counts"]["succeeded"] == 0 and batch["links"]["zip"] is None
            assert not old_zip.exists()
            assert (settings.state_dir / "failed" / batch_id / "unverified-previous-export.zip").exists()
            assert (await client.get(f"/batches/{batch_id}/zip")).status_code == 409

    asyncio.run(run())


def test_migration_keeps_candidates_and_requeues_missing_files(tmp_path):
    settings = Settings(data_dir=tmp_path)
    valid = write_image(tmp_path / "input" / "valid.png", "red")
    missing = write_image(tmp_path / "input" / "missing.png", "yellow")
    batch_id = "old-batch"
    inputs = sorted((source.name, sha256_file(source)) for source in (valid, missing))
    manifest = sha256(json.dumps(["en", inputs], ensure_ascii=False).encode("utf-8")).hexdigest()
    db = Database(tmp_path / "translator.db")
    db.initialize()
    db.create_batch(batch_id, "en", None, "{}", inputs, manifest)
    first = db.claim()
    db.finish(first, "needs_review", output_path=f"review/{batch_id}/001/missing.png",
              output_hash="missing-hash")
    second = db.claim()
    saved = write_image(tmp_path / "review" / batch_id / "002" / valid.name, "green")
    saved_bytes = saved.read_bytes()
    screenshot = write_image(tmp_path / "logs" / batch_id / "preview.png", "green")
    db.finish(second, "needs_review", output_path=saved.relative_to(tmp_path).as_posix(),
              output_hash=sha256_file(saved), evidence={"screenshots": [str(screenshot)]})
    calls = []

    async def translate(source, destination, _target):
        calls.append(source.name)
        return write_image(destination / source.name, "blue")

    async def run():
        async with client_for(settings, translate) as client:
            previous = (await client.get(f"/batches/{batch_id}")).json()
            candidate = previous["images"][1]
            assert Path(candidate["evidence"]["screenshots"][0]).is_file()
            assert (await client.get(candidate["review"]["candidate"])).content == saved_bytes
            assert (tmp_path / candidate["output_path"]).read_bytes() == saved_bytes
            response = await client.post("/batches", json={})
            assert response.status_code == 202 and response.json()["id"] == batch_id
            batch = await wait_for_status(client, batch_id, "needs_review")
            assert [image["attempts"] for image in batch["images"]] == [2, 1]
            assert calls == [missing.name]
            assert export_batch(settings, batch_id) == 2
            assert (tmp_path / "translated_png" / valid.name).read_bytes() == saved_bytes
            approved = await client.post(candidate["review"]["submit"], json={"decision": "approve"})
            assert approved.status_code == 200
            assert {path.name for path in tmp_path.iterdir()} == {"input", "output", "translated_png"}

    asyncio.run(run())


def test_duplicate_active_manifest_uses_the_same_job_across_request_keys(tmp_path):
    settings = Settings(data_dir=tmp_path)
    write_image(tmp_path / "input" / "poster.png", "red")
    calls = []

    async def translate(source, destination, target):
        calls.append(target)
        return write_image(destination / source.name, "blue")

    async def run():
        async with client_for(settings, translate) as client:
            first = await client.post("/batches", json={"request_key": "n8n-run-1"})
            second = await client.post("/batches", json={"request_key": "n8n-run-2"})
            assert first.json()["id"] == second.json()["id"]
            await approve_pending(client, first.json()["id"])
            retried = await client.post("/batches", json={"request_key": "n8n-run-2"})
            assert retried.json()["id"] == first.json()["id"]
            assert calls == ["en"]

    asyncio.run(run())


def test_an_operator_can_confirm_unchanged_input_is_already_in_the_target_language(tmp_path):
    settings = Settings(data_dir=tmp_path)
    original = write_image(tmp_path / "input" / "poster.png", "red")

    async def translate(source, destination, _target):
        result = destination / source.name
        result.parent.mkdir(parents=True)
        result.write_bytes(source.read_bytes())
        return result

    async def run():
        async with client_for(settings, translate) as client:
            submitted = await client.post("/batches", json={})
            batch = await wait_for_status(client, submitted.json()["id"], "failed")
            item = batch["images"][0]
            assert item["error_code"] == "UNCHANGED_OUTPUT"
            assert item["original_sha256"] == item["output_sha256"] == sha256_file(original)
            confirmed = await client.post(
                item["review"]["submit"], json={"decision": "already_target"}
            )
            assert confirmed.json()["status"] == "already_target"
            assert confirmed.json()["counts"]["succeeded"] == 0
            assert confirmed.json()["links"]["zip"] is None

    asyncio.run(run())


def test_retry_limit_keeps_timed_out_image_outside_the_zip(tmp_path):
    settings = Settings(data_dir=tmp_path, max_attempts=2, retry_delay_seconds=0)
    write_image(tmp_path / "input" / "poster.png", "red")

    async def translate(_source, _destination, _target):
        raise TranslationRetryableError("Preview timed out.", code="TRANSLATION_TIMEOUT")

    async def run():
        async with client_for(settings, translate) as client:
            submitted = await client.post("/batches", json={})
            batch_id = submitted.json()["id"]
            batch = await wait_for_status(client, batch_id, "failed")
            image = batch["images"][0]
            assert image["error_code"] == "TRANSLATION_TIMEOUT"
            assert [item["outcome"] for item in image["history"]] == ["retry", "failed"]
            assert batch["links"]["zip"] is None
            assert (await client.get(f"/batches/{batch_id}/zip")).status_code == 409

    asyncio.run(run())


def test_source_language_is_forwarded_and_separates_batch_and_image_reuse(tmp_path):
    settings = Settings(data_dir=tmp_path)
    write_image(tmp_path / "input" / "poster.png", "red")
    calls = []

    @asynccontextmanager
    async def session(_settings):
        async def translate(source, destination, target, *, source_language, debug_directory):
            calls.append((source_language, target))
            color = "blue" if source_language == "de" else "green"
            return write_image(destination / source.name, color)

        yield translate

    async def run():
        app = create_app(settings, session)
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
                bad = await client.post("/batches", json={"source_language": "en", "target_language": "en"})
                assert bad.status_code == 422
                auto = (await client.post("/batches", json={})).json()
                await wait_for_status(client, auto["id"], "needs_review")

                german = (await client.post("/batches", json={"source_language": "de"})).json()
                assert auto["source_language"] == "auto"
                assert german["source_language"] == "de"
                assert german["id"] != auto["id"]
                german = await approve_pending(client, german["id"])
                auto = await approve_pending(client, auto["id"])

                repeated = (await client.post("/batches", json={"source_language": "de"})).json()
                repeated = await wait_for_status(client, repeated["id"], "completed")
                assert repeated["counts"]["reused"] == 1
                assert repeated["images"][0]["output_sha256"] == german["images"][0]["output_sha256"]
                assert repeated["images"][0]["output_sha256"] != auto["images"][0]["output_sha256"]
                assert calls == [("auto", "en"), ("de", "en")]

    asyncio.run(run())
