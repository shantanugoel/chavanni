"""Private file permissions for everything Chavanni stores (issue #31).

The database, raw statements, backups, lock files and config hold a household's financial data, so
only the user running the app may read them: folders are 0700 and files 0600.

Three layers keep that true:

- every CLI command tightens the process umask to 077 first (`restrict_process_umask`), so files
  that any code creates, such as the raw statement `commit_import` writes, start out private;
- code that creates files or folders itself uses `ensure_private_dir` / `private_file` instead of
  relying on the umask, and the migration runner, backups and restore finish with a fix-up pass;
- `harden_permissions` walks the data and config folders and tightens whatever is looser, which
  repairs databases, backups and raw statements written by older versions. `Config.ensure_dirs()`
  runs it at every startup. Failures (for example a file owned by another user) are returned as
  warnings and logged; they never stop the app.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path
from typing import IO

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
PRIVATE_UMASK = 0o077
_DB_SIDECARS = ("-wal", "-shm", "-journal")

log = logging.getLogger(__name__)


def restrict_process_umask() -> int:
    """Make everything this process creates private to the user. Returns the previous umask."""
    return os.umask(PRIVATE_UMASK)


def ensure_private_dir(path: Path) -> None:
    """Create `path` (and missing parents) as 0700 and tighten it if it already exists looser.

    Only the leaf is changed; parents created on the way keep the default mode, because they may be
    shared locations such as `~/.local/share`.
    """
    path.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
    _tighten(path, PRIVATE_DIR_MODE)


def private_file(path: Path) -> None:
    """Tighten an existing file to 0600 (no-op if it is missing or already private)."""
    if path.is_file() and not path.is_symlink():
        _tighten(path, PRIVATE_FILE_MODE)


def open_private_lock_file(path: Path, mode: str = "a") -> IO[str]:
    """Open a lock file for `flock`, creating it as 0600 and tightening one an older version made."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if mode == "w" else os.O_APPEND)
    fd = os.open(path, flags, PRIVATE_FILE_MODE)
    try:
        _tighten_fd(fd)
    except OSError as exc:
        log.warning("Could not make %s private (%s).", path, exc.strerror or exc)
    return os.fdopen(fd, mode)


def _tighten_fd(fd: int) -> None:
    if stat.S_IMODE(os.fstat(fd).st_mode) != PRIVATE_FILE_MODE:
        os.fchmod(fd, PRIVATE_FILE_MODE)


def private_database_files(db_path: Path) -> None:
    """Tighten a SQLite database and its `-wal`, `-shm` and `-journal` files."""
    private_file(db_path)
    for suffix in _DB_SIDECARS:
        private_file(db_path.with_name(db_path.name + suffix))


def _tighten(path: Path, mode: int) -> None:
    """chmod `path` to `mode`; raises OSError if that is not possible."""
    current = stat.S_IMODE(path.stat().st_mode)
    if current != mode:
        os.chmod(path, mode)


def harden_permissions(*roots: Path) -> list[str]:
    """Make every folder under (and including) each root 0700 and every file 0600.

    Symbolic links are skipped, not followed. Returns one human-readable warning per path that could
    not be changed; each is also logged. Never raises for a file-system problem.
    """
    warnings: list[str] = []

    def fix(path: Path, mode: int) -> None:
        try:
            _tighten(path, mode)
        except FileNotFoundError:
            pass  # removed by another process meanwhile
        except OSError as exc:
            msg = (
                f"Could not make {path} private ({exc.strerror or exc}). Other users on this machine "
                f"may be able to read it. Fix it with: chmod {mode:o} {path}"
            )
            warnings.append(msg)
            log.warning(msg)

    for root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        fix(root, PRIVATE_DIR_MODE)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            base = Path(dirpath)
            for name in dirnames:
                p = base / name
                if not p.is_symlink():
                    fix(p, PRIVATE_DIR_MODE)
            for name in filenames:
                p = base / name
                if not p.is_symlink():
                    fix(p, PRIVATE_FILE_MODE)
    return warnings
