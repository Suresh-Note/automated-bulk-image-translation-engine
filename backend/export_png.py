"""Publish the launcher batch as a flat folder of translated PNG copies."""

import argparse
from pathlib import Path
import sqlite3
from uuid import uuid4

from backend.config import SETTINGS, Settings
from backend.database import Database
from backend.main import worker_lock
from backend.utils import available_translations, save_png, sha256_file, unique_png_name


def generated_files(folder: Path) -> list[Path]:
    if folder.is_symlink() or folder.is_junction():
        raise ValueError(f"{folder.name} must be a local results folder.")
    files = list(folder.iterdir())
    if any(not f.is_file() or f.is_symlink() or f.suffix.lower() != ".png" for f in files):
        raise ValueError(f"{folder.name} contains unexpected files. Move them out before refreshing the PNGs.")
    return files


def remove_export_folder(folder: Path) -> None:
    for file in generated_files(folder):
        file.unlink()
    folder.rmdir()


def export_batch(settings: Settings, batch_id: str) -> int:
    root = settings.data_dir
    results = root / "translated_png"
    staging = settings.state_dir / ".staging"
    if staging.resolve() != staging:
        raise ValueError("The staging folder must be inside the translation state directory.")
    staging.mkdir(parents=True, exist_ok=True)
    backup = staging / "previous-translated-png"
    with worker_lock(staging / "translated-png.lock"):
        try:
            batch = Database(settings.state_dir / "translator.db").snapshot(batch_id)
        except sqlite3.OperationalError as error:
            raise RuntimeError("The batch database is unavailable. Start the current project backend first.") from error
        if batch is None:
            raise ValueError("Batch not found.")
        images = available_translations(batch["images"])
        if not images:
            return 0

        if backup.exists():
            if not results.exists():
                generated_files(backup)
                backup.rename(results)
            else:
                remove_export_folder(backup)

        prepared = staging / f"translated-png-{uuid4().hex}"
        prepared.mkdir()
        try:
            used = set()
            for item in images:
                source = settings.artifact_path(item["output_path"]).resolve()
                if not (source.is_relative_to(settings.state_dir / "review") or source.is_relative_to(root / "output")):
                    raise ValueError(f"Unexpected storage path for {item['filename']}.")
                if sha256_file(source) != item["output_sha256"]:
                    raise ValueError(f"Cannot verify translated file {item['filename']}.")
                name = unique_png_name(item["filename"], used)
                with (prepared / name).open("wb") as output:
                    save_png(source, output)

            if results.exists():
                generated_files(results)
                results.rename(backup)
            try:
                prepared.rename(results)
            except OSError:
                if backup.exists() and not results.exists():
                    backup.rename(results)
                raise
            if backup.exists():
                remove_export_folder(backup)
        finally:
            if prepared.exists():
                remove_export_folder(prepared)
        return len(images)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch_id")
    args = parser.parse_args()
    try:
        print(export_batch(SETTINGS, args.batch_id))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"PNG export failed: {error}\n")


if __name__ == "__main__":
    main()
