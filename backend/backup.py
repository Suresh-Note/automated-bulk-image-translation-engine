"""Create portable workspace archives and restore them into a fresh directory."""

import argparse
from contextlib import closing
from datetime import datetime
import os
from ntpath import isreserved
from pathlib import Path
from shutil import copyfileobj, rmtree
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from backend.config import SETTINGS, PROJECT_ROOT, Settings
from backend.main import worker_lock


FORMAT = b"image-text-translate workspace v1\n"
DATA = {"input", "output", "translated_png"}
STATE = {"users", ".staging", "review", "reports", "failed", "logs"}


def database_check(path: Path) -> None:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("The workspace database failed its integrity check.")
        db.execute("SELECT id FROM batches LIMIT 1")
        db.execute("SELECT position FROM jobs LIMIT 1")


def backup(destination: Path, settings: Settings = SETTINGS) -> None:
    destination = destination.absolute()
    state = settings.state_dir
    database = state / "translator.db"
    if not database.is_file() or database.resolve() != database:
        raise ValueError("Start the workspace once to create its database, then stop the backend.")
    if any(destination.resolve().is_relative_to(folder) for folder in (settings.data_dir, state)):
        raise ValueError("Save the backup outside the data and state folders.")
    with worker_lock(state / ".worker.lock"), TemporaryDirectory(dir=destination.parent) as tmp:
        snapshot = Path(tmp) / "translator.db"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(snapshot)) as target:
                source.backup(target)
        database_check(snapshot)
        archive = Path(tmp) / "backup.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=1) as output:
            output.writestr("format.txt", FORMAT)
            output.write(snapshot, "state/translator.db")
            for section, root, allowed in (("data", settings.data_dir, DATA), ("state", state, STATE)):
                for name in sorted(allowed):
                    folder = root / name
                    if not folder.exists():
                        continue
                    if folder.resolve() != folder:
                        raise ValueError(f"Cannot back up linked directory {folder}.")
                    for path in folder.rglob("*"):
                        if path.resolve() != path:
                            raise ValueError(f"Cannot back up linked path {path}.")
                        if path.is_file():
                            output.write(path, f"{section}/{path.relative_to(root).as_posix()}")
        # Publish a complete archive without replacing an existing backup.
        archive.chmod(0o600)
        if os.name == "nt":
            archive.rename(destination)
        else:
            os.link(archive, destination)


def restore(archive: Path, destination: Path) -> Path:
    destination = destination.absolute()
    # Reserve a fresh root before extraction. A failed restore removes only this new root.
    destination.mkdir(mode=0o700)
    try:
        roots = {"data": destination / "data", "state": destination / ".local/translation-state/data"}
        with ZipFile(archive) as source:
            if source.getinfo("format.txt").file_size != len(FORMAT) or source.read("format.txt") != FORMAT:
                raise ValueError("Choose an Image Text Translate workspace backup.")
            for entry in source.infolist():
                if entry.filename == "format.txt":
                    continue
                section, *parts = entry.filename.split("/")
                if section not in roots or not parts or any(
                    p in {"", ".", ".."} or "\\" in p or isreserved(p) for p in parts
                ):
                    raise ValueError("Invalid path in backup.")
                allowed = DATA if section == "data" else STATE
                if not (section == "state" and parts == ["translator.db"]) and (len(parts) < 2 or parts[0] not in allowed):
                    raise ValueError("Unexpected file in workspace backup.")
                path = roots[section].joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as incoming, path.open("xb") as output:
                    copyfileobj(incoming, output)
        database_check(roots["state"] / "translator.db")
        roots["data"].mkdir(exist_ok=True)
        return roots["data"]
    except BaseException:
        rmtree(destination)
        raise


def desktop() -> None:
    from tkinter import Tk, ttk, filedialog, messagebox
    from dotenv import set_key

    window = Tk()
    window.title("Workspace backup and restore")
    frame = ttk.Frame(window, padding=16)
    frame.pack()

    def run(create: bool) -> None:
        try:
            if create:
                name = filedialog.asksaveasfilename(defaultextension=".zip", initialfile=datetime.now().strftime("workspace-%Y%m%d-%H%M%S.zip"))
                if name:
                    backup(Path(name))
                    messagebox.showinfo("Backup complete", name)
            else:
                name = filedialog.askopenfilename(filetypes=[("Workspace backup", "*.zip")])
                if not name:
                    return
                folder = filedialog.askdirectory(title="Choose where to create the restored workspace")
                if folder:
                    data = restore(Path(name), Path(folder) / ("restored-" + uuid4().hex[:8]))
                    if messagebox.askyesno("Restore complete", f"Use {data} the next time you start the app?"):
                        set_key(str(PROJECT_ROOT / ".env"), "DATA_DIR", data.as_posix())
                        messagebox.showinfo("Workspace selected", "Restart the backend and open the workspace.")
        except (OSError, ValueError, RuntimeError, BadZipFile, KeyError, sqlite3.Error) as error:
            messagebox.showerror("Workspace operation failed", str(error))

    ttk.Label(frame, text="Stop the backend before creating a backup.").pack(pady=4)
    ttk.Button(frame, text="Create backup", command=lambda: run(True)).pack(fill="x", pady=4)
    ttk.Button(frame, text="Restore backup", command=lambda: run(False)).pack(fill="x", pady=4)
    window.mainloop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("create").add_argument("archive", type=Path)
    load = commands.add_parser("restore")
    load.add_argument("archive", type=Path)
    load.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "create":
        backup(args.archive)
    elif args.command == "restore":
        print(restore(args.archive, args.destination))
    else:
        desktop()
