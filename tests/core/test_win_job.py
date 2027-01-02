"""Tests for Windows Job Object limits and cross-platform memory helper fallbacks."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from chavanni.core import win_job


def test_win_job_helpers_safe_on_current_platform() -> None:
    avail = win_job.available_memory_bytes()
    rss = win_job.process_rss_bytes(os.getpid())
    peak = win_job.peak_rss_bytes()
    if os.name == "nt":
        assert avail is not None and avail > 0
        assert rss is not None and rss > 0
        assert peak > 0
    else:
        assert avail is None
        assert rss is None
        assert peak == 0
        assert win_job.create_memory_job(64 * 1024 * 1024) is None
        assert win_job.assign_process_to_job(None, os.getpid()) is False
        win_job.close_job(None)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object enforcement test")
def test_windows_job_object_enforces_memory_limit() -> None:
    limit_bytes = 96 * 1024 * 1024
    alloc_bytes = 256 * 1024 * 1024
    child_code = (
        "import sys; "
        "sys.stdin.readline(); "
        f"buf = bytearray({alloc_bytes}); "
        "buf[0] = 1; "
        "print(len(buf))"
    )
    job = win_job.create_memory_job(limit_bytes)
    proc = subprocess.Popen(
        [sys.executable, "-P", "-B", "-c", child_code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert win_job.assign_process_to_job(job, proc.pid) is True
        assert proc.stdin is not None
        proc.stdin.write(b"go\n")
        proc.stdin.flush()
        proc.stdin.close()
        out, err = proc.communicate(timeout=15)
        assert proc.returncode != 0, f"expected failure under memory cap, got stdout={out!r}"
        assert b"MemoryError" in err or proc.returncode != 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        win_job.close_job(job)
