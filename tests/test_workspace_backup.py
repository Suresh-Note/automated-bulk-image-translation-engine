from zipfile import ZipFile

import pytest

from backend.backup import backup, restore
from backend.config import Settings
from backend.database import Database
from backend.main import BatchService


def test_portable_backup_round_trip_and_failed_restore(tmp_path):
    settings = Settings(data_dir=tmp_path / "custom")
    service = BatchService(settings)
    handler = service.initialize()
    handler.close()
    (settings.data_dir / "input" / "example.png").write_bytes(b"sample")
    (settings.data_dir / ".env").write_text("PRIVATE=unrelated")
    service.db.create_batch("sample", "en", None, "{}", [("example.png", "a" * 64)], "sample")
    archive = tmp_path / "workspace.zip"
    backup(archive, settings)
    with ZipFile(archive) as contents:
        assert not any(name.endswith(".env") for name in contents.namelist())
    data = restore(archive, tmp_path / "new")
    assert (data / "input" / "example.png").read_bytes() == b"sample"
    db = Database(Settings(data_dir=data).state_dir / "translator.db")
    assert db.snapshot("sample")["images"][0]["filename"] == "example.png"
    assert db.submitted_images(["a" * 64], "auto", "en", "") == {"a" * 64: "sample"}
    assert db.submitted_images(["a" * 64], "auto", "en", "another-owner") == {}
    assert db.submitted_images(["a" * 64], "auto", "fr", "") == {}
    with pytest.raises(FileExistsError):
        restore(archive, tmp_path / "new")
    with ZipFile(archive, "a") as contents:
        contents.writestr("data/input/../outside", b"invalid")
    with pytest.raises(ValueError, match="Invalid path"):
        restore(archive, tmp_path / "broken")
    assert not (tmp_path / "broken").exists()
