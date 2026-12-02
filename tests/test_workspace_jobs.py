from concurrent.futures import ThreadPoolExecutor
import os
from time import time
from uuid import uuid4

import pytest
from PIL import Image

from backend.config import Settings
from backend.database import Database, MemberLimitError
from backend.main import BatchRequest, BatchService
from backend.utils import sha256_file


def test_estimate_uses_completed_work_and_hides_on_pause(tmp_path):
    service = BatchService(Settings(data_dir=tmp_path / "data"))
    service.initialize().close()
    service.db.create_batch("eta", "en", None, "{}", [("a.png", "a"), ("b.png", "b")], "manifest")
    assert service.progress("eta")["estimated_seconds"] is None
    first = service.db.claim()
    service.db.finish(first, "already_target")
    with service.db._transaction(write=True) as connection:
        connection.execute("UPDATE attempts SET started_at=finished_at-10 WHERE batch_id='eta'")
    assert service.progress("eta")["estimated_seconds"] == [8, 12]
    service.db.finish(service.db.claim(), "access", message="Provider unavailable")
    assert service.progress("eta")["estimated_seconds"] is None


def test_shared_queue_priorities_quota_cancel_retry_and_retention(tmp_path):
    settings = Settings(data_dir=tmp_path, retention_days=1)
    service = BatchService(settings)
    logger = service.initialize()
    try:
        first, second = str(uuid4()), str(uuid4())
        service.db.add_member(first, "first@example.test", 1, 50)
        service.db.add_member(second, "second@example.test", 4, 50)
        sources = {}
        for owner in (first, second):
            directory = settings.input_directory(owner)
            directory.mkdir(parents=True)
            for name in ("one.png", "two.png"):
                image = directory / name
                Image.new("RGB", (16, 12), "red").save(image)
                sources[owner, name] = image

        ordinary = service.submit(BatchRequest(files=["one.png"]), first)
        assert service.db.remaining_images(first) == 0
        assert service.db.remaining_images(second) == 4
        with pytest.raises(MemberLimitError, match="quota reached"):
            service.submit(BatchRequest(files=["two.png"]), first)
        urgent = service.submit(BatchRequest(files=["one.png", "two.png"]), second)
        service.db.set_priority(urgent, 2)
        running = service.db.claim()
        assert running["batch_id"] == urgent
        assert service.db.claim() is None
        service.db.cancel_batch(urgent)
        middle = service.snapshot(urgent)
        assert middle["poll"] and middle["counts"]["cancelled"] == 1
        service.db.finish(running, "failed")
        assert service.snapshot(urgent)["status"] == "cancelled"
        assert service.retry(urgent, second)["status"] == "queued"
        ordinary_job = service.db.claim()
        assert ordinary_job["batch_id"] == ordinary
        service.db.finish(ordinary_job, "already_target")
        resumed = service.db.claim()
        assert resumed["batch_id"] == urgent and resumed["attempts"] == 2
        service.db.finish(resumed, "already_target")
        service.db.finish(service.db.claim(), "already_target")
        assert service.snapshot(urgent)["status"] == "already_target"
        assert service.db.dashboard()["members"][1]["used"] == 2

        expired_path = service.folder("review", second) / urgent / "001" / "result.png"
        expired_path.parent.mkdir(parents=True)
        Image.new("RGB", (16, 12), "blue").save(expired_path)
        old = time() - 2 * 86400
        for name in ("one.png", "two.png"):
            os.utime(sources[second, name], (old, old))
        with service.db._transaction(write=True) as connection:
            connection.execute("UPDATE batches SET updated_at=? WHERE id=?", (old, urgent))
        service.clean_expired_artifacts()
        assert not expired_path.exists()
        assert not sources[second, "one.png"].exists()
        assert service.snapshot(urgent)["artifacts_expired_at"]
        assert service.snapshot(ordinary)["status"] == "already_target"
        assert sha256_file(sources[first, "one.png"])
    finally:
        logger.close()


def test_queue_positions_rotate_between_owners_and_survive_restart(tmp_path):
    path = tmp_path / "queue.db"
    database = Database(path)
    database.initialize()
    first, second, third = (str(uuid4()) for _ in range(3))
    large, urgent, small, newest = (uuid4().hex for _ in range(4))
    for owner, name in ((first, "first"), (second, "second"), (third, "third")):
        database.add_member(owner, f"{name}@example.test", 100, 50)
    for batch, owner, size in ((large, first, 4), (urgent, first, 2), (small, second, 2), (newest, third, 1)):
        database.create_batch(batch, "en", None, "{}", [(f"{i}.png", "hash") for i in range(size)], batch, owner=owner)
    assert database.set_priority(urgent, 2)
    assert [row["id"] for row in database.dashboard()["queue"]] == [urgent, small, newest, large]
    assert database.snapshot(small)["queue"] == {"state": "waiting", "position": 2}

    with ThreadPoolExecutor(max_workers=3) as workers:
        claims = list(workers.map(lambda _: database.claim(), range(3)))
    active = [job for job in claims if job is not None]
    assert len(active) == 1 and active[0]["batch_id"] == urgent
    assert database.snapshot(urgent)["queue"] == {"state": "processing", "position": None}
    assert database.snapshot(small)["queue"]["position"] == 1

    # An interrupted turn is recovered as pending, while its owner's last turn persists.
    database = Database(path)
    database.initialize()
    database.recover()
    assert database.snapshot(urgent)["images"][0]["history"][0]["outcome"] == "interrupted"
    assert database.snapshot(urgent)["status"] == "queued"
    for expected in (small, newest, urgent, small, urgent, large):
        job = database.claim()
        assert job["batch_id"] == expected
        database.finish(job, "already_target")


def test_delayed_retry_and_provider_pause_have_distinct_queue_states(tmp_path):
    database = Database(tmp_path / "queue.db")
    database.initialize()
    first, second = (str(uuid4()) for _ in range(2))
    delayed, ready = (uuid4().hex for _ in range(2))
    for owner, batch in ((first, delayed), (second, ready)):
        database.add_member(owner, f"{owner}@example.test", 100, 50)
        database.create_batch(batch, "en", None, "{}", [("image.png", "hash")], batch, owner=owner)
    active = database.claim()
    assert active["batch_id"] == delayed
    database.finish(active, "retry", retry_delay=60)
    assert database.snapshot(delayed)["queue"] == {"state": "retry_wait", "position": None}
    assert database.snapshot(ready)["queue"] == {"state": "waiting", "position": 1}

    active = database.claim()
    assert active["batch_id"] == ready
    database.finish(active, "access", message="Provider pause")
    assert database.claim() is None
    assert database.snapshot(ready)["queue"] == {"state": "paused", "position": None}
    assert database.snapshot(delayed)["queue"] == {"state": "provider_paused", "position": None}
    assert "id" not in database.snapshot(delayed)["provider_pause"]


def test_overlapping_large_batches_share_worker_turns(tmp_path):
    database = Database(tmp_path / "queue.db")
    database.initialize()
    sizes = {}
    for count in (100, 50, 30):
        owner, batch = str(uuid4()), uuid4().hex
        database.add_member(owner, f"member-{count}@example.test", 200, 50)
        database.create_batch(batch, "en", None, "{}", [(f"{i}.png", "hash") for i in range(count)], batch, owner=owner)
        sizes[batch] = count

    processed = []
    for _ in range(sum(sizes.values())):
        job = database.claim()
        assert job is not None
        processed.append(job["batch_id"])
        database.finish(job, "already_target")

    for offset in range(0, 90, 3):
        assert set(processed[offset : offset + 3]) == sizes.keys()
    assert {batch: processed.count(batch) for batch in sizes} == sizes
    assert all(database.progress(batch)["status"] == "already_target" for batch in sizes)
    cancelled = uuid4().hex
    database.create_batch(cancelled, "en", None, "{}", [("cancel.png", "hash")], cancelled, owner=owner)
    assert database.progress(cancelled)["status"] == "queued"
    database.cancel_batch(cancelled)
    assert database.progress(cancelled)["status"] == "cancelled"
    assert database.claim() is None
