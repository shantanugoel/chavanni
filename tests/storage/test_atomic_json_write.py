"""Issue #391: a failed atomic JSON write must not leave its temp file behind."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from chavanni.core.backup_folders import _write_json_atomic


def _temp_files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


def _enospc(*_args: object, **_kwargs: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def test_replace_failure_keeps_the_old_file_and_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "copy-meta.json"
    target.write_text('{"old": true}\n', encoding="utf-8")
    monkeypatch.setattr(os, "replace", _enospc)

    with pytest.raises(OSError):
        _write_json_atomic(target, {"format": "chavanni-copy"})

    assert _temp_files(tmp_path) == []
    assert target.read_text(encoding="utf-8") == '{"old": true}\n'


def test_fsync_failure_leaves_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "copy-meta.json"
    target.write_text('{"old": true}\n', encoding="utf-8")
    monkeypatch.setattr(os, "fsync", _enospc)

    with pytest.raises(OSError):
        _write_json_atomic(target, {"format": "chavanni-copy"})

    assert _temp_files(tmp_path) == []
    assert target.read_text(encoding="utf-8") == '{"old": true}\n'


def test_a_short_write_still_writes_the_whole_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "copy-meta.json"
    real_write = os.write

    def short_write(fd: int, data: bytes | memoryview) -> int:
        return real_write(fd, bytes(data)[:3])

    monkeypatch.setattr(os, "write", short_write)
    _write_json_atomic(target, {"format": "chavanni-copy", "n": 1})

    assert _temp_files(tmp_path) == []
    assert json.loads(target.read_text(encoding="utf-8")) == {"format": "chavanni-copy", "n": 1}
