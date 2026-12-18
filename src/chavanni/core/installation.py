"""Stable random id for this Chavanni installation (issue #33 review B)."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from chavanni.core.permissions import PRIVATE_FILE_MODE, ensure_private_dir

INSTALLATION_ID_FILENAME = "installation_id"
_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def installation_id_path(config: object) -> Path:
    return Path(config.config_dir) / INSTALLATION_ID_FILENAME


def read_installation_id(config: object) -> str | None:
    path = installation_id_path(config)
    try:
        if not path.is_file() or path.is_symlink():
            return None
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if _ID_RE.match(value) else None


def installation_id(config: object) -> str:
    """Return this installation's id, creating the private file on first use."""
    existing = read_installation_id(config)
    if existing is not None:
        return existing
    config_dir = Path(config.config_dir)
    ensure_private_dir(config_dir)
    value = uuid.uuid4().hex
    path = config_dir / INSTALLATION_ID_FILENAME
    tmp = config_dir / f".{INSTALLATION_ID_FILENAME}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE_MODE)
    try:
        os.write(fd, (value + "\n").encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return value


def is_valid_installation_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))
