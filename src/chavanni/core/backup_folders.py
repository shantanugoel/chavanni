"""The optional second backup folder, its ownership marker, and safe copy cleanup (issue #33).

A mounted drive that is not mounted leaves an empty mount-point directory on the same disk behind.
Chavanni marks a second backup folder with a small marker file when the folder is configured (while
it is mounted). On every backup the marker must still be there; a fresh directory on another disk
may get one the first time, but an unmarked folder on the same filesystem as the data folder is
refused so an unmounted drive is never silently replaced by a folder on the boot disk.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from chavanni.core.permissions import PRIVATE_DIR_MODE, PRIVATE_FILE_MODE

if TYPE_CHECKING:
    from chavanni.core.config import Config

log = logging.getLogger(__name__)

MARKER_FILENAME = ".chavanni-backup-folder"
MARKER_TEXT = "Chavanni second backup folder\n"
SECOND_DAILY_RE = re.compile(r"^chavanni-(\d{4}-\d{2}-\d{2})\.db$")
SECOND_MONTHLY_RE = re.compile(r"^chavanni-(\d{4}-\d{2})\.db$")


class SecondBackupError(RuntimeError):
    """The second backup folder is missing, unavailable, or not ours."""


def marker_path(folder: Path) -> Path:
    return folder / MARKER_FILENAME


def has_valid_marker(folder: Path) -> bool:
    marker = marker_path(folder)
    try:
        if marker.is_symlink() or not marker.is_file():
            return False
        return marker.read_text(encoding="utf-8") == MARKER_TEXT
    except OSError:
        return False


def ensure_second_folder_ready(
    folder: Path,
    data_dir: Path,
    *,
    allow_create_marker_on_same_device: bool = False,
) -> None:
    """Refuse unless `folder` exists, is a folder and belongs to Chavanni (has our marker).

    A missing marker is created only for a folder on a different filesystem/device (a mounted drive
    that is present) or when configuring the setting explicitly (`allow_create_marker_on_same_device`).
    """
    try:
        st = folder.stat()
    except FileNotFoundError as exc:
        raise SecondBackupError(f"The second backup folder {folder} does not exist.") from exc
    except OSError as exc:
        raise SecondBackupError(
            f"The second backup folder {folder} cannot be read ({exc.strerror or exc})."
        ) from exc
    if not stat.S_ISDIR(st.st_mode):
        raise SecondBackupError(f"The second backup location {folder} is not a folder.")
    if marker_path(folder).exists():
        if not has_valid_marker(folder):
            raise SecondBackupError(
                f"{folder} contains {MARKER_FILENAME}, but it is not a Chavanni backup folder marker."
            )
        return
    same_device = False
    try:
        same_device = st.st_dev == data_dir.stat().st_dev
    except OSError:
        pass
    if same_device and not allow_create_marker_on_same_device:
        raise SecondBackupError(
            f"{folder} has no Chavanni marker file ({MARKER_FILENAME}) and is on the same disk as "
            "the data folder. If this is a mounted drive that is not mounted, mount it first; "
            "otherwise save the second backup folder again in Settings while it is available."
        )
    try:
        _write_marker(folder)
    except OSError as exc:
        raise SecondBackupError(
            f"Could not create the marker file in {folder} ({exc.strerror or exc}). Is it writable?"
        ) from exc


def try_mark_configured_folder(folder: Path, data_dir: Path) -> str | None:
    """Best-effort marker creation when the setting is saved; returns a warning or None."""
    try:
        ensure_second_folder_ready(
            folder, data_dir, allow_create_marker_on_same_device=True
        )
        return None
    except (SecondBackupError, OSError) as exc:
        return str(exc)


def _write_marker(folder: Path) -> None:
    tmp = folder / f".{MARKER_FILENAME}.{os.getpid()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp, flags, PRIVATE_FILE_MODE)
    try:
        os.write(fd, MARKER_TEXT.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.replace(tmp, marker_path(folder))
        fsync_dir(folder)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def ensure_second_subdir(folder: Path, name: str) -> Path:
    dest = folder / name
    dest.mkdir(mode=PRIVATE_DIR_MODE, exist_ok=True)
    try:
        os.chmod(dest, PRIVATE_DIR_MODE)
    except OSError:
        pass
    return dest


def fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)




def list_backup_files(config: Config) -> list[dict[str, object]]:
    """Every backup file Settings lists, including pre-migration and pre-restore folders.

    Each entry carries the path and a ready `chavanni restore <file>` command so the user can
    restore that exact copy from the Settings screen.
    """
    backups_dir = Path(config.backups_dir)
    entries: list[dict[str, object]] = []

    def add(path: Path, kind: str, *, name: str | None = None, verified: bool = True) -> None:
        try:
            st = path.stat()
        except OSError:
            return
        if not path.is_file():
            return
        entries.append(
            {
                "name": name or path.name,
                "kind": kind,
                "size_bytes": st.st_size,
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat(),
                "path": str(path),
                "restore_command": f"chavanni restore {shlex.quote(str(path))}",
                "verified": verified,
                "_mtime_ns": st.st_mtime_ns,
            }
        )

    for kind in ("daily", "monthly"):
        folder = backups_dir / kind
        try:
            paths = sorted(folder.glob("chavanni-*.db"), reverse=True)
        except OSError:
            paths = []
        for path in paths:
            add(path, kind)
    pre_migration = backups_dir / "pre-migration"
    try:
        for path in sorted(pre_migration.glob("*.db"), reverse=True):
            add(path, "pre-migration")
    except OSError:
        pass
    pre_restore = backups_dir / "pre-restore"
    try:
        for path in sorted(pre_restore.glob("*.db"), reverse=True):
            add(path, "pre-restore")
        for directory in sorted(pre_restore.glob("*-unverified"), reverse=True):
            inner = directory / "chavanni.db"
            if inner.is_file():
                add(inner, "pre-restore", name=f"{directory.name}/chavanni.db", verified=False)
            else:
                # A damaged live database with no main file (only sidecars): still list it.
                files = sorted(directory.iterdir()) if directory.is_dir() else []
                if files:
                    entries.append(
                        {
                            "name": directory.name,
                            "kind": "pre-restore",
                            "size_bytes": sum(f.stat().st_size for f in files if f.is_file()),
                            "modified_at": datetime.fromtimestamp(
                                directory.stat().st_mtime, tz=UTC
                            ).isoformat(),
                            "path": str(directory),
                            "restore_command": None,
                            "verified": False,
                            "_mtime_ns": directory.stat().st_mtime_ns,
                        }
                    )
    except OSError:
        pass
    entries.sort(key=lambda e: (str(e["modified_at"]), int(e["_mtime_ns"])), reverse=True)
    for entry in entries:
        entry.pop("_mtime_ns", None)
    return entries


def prune_own_copies(directory: Path, pattern: re.Pattern[str], keep: int) -> list[Path]:
    """Remove old copies only when this app created them (exact name pattern and regular file)."""
    removed: list[Path] = []
    try:
        candidates = sorted(
            (p for p in directory.iterdir() if p.is_file() and not p.is_symlink() and pattern.match(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
    except OSError:
        return removed
    for old in candidates[keep:]:
        try:
            old.unlink()
            removed.append(old)
        except OSError:
            pass
    return removed
