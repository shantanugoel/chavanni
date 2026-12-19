"""Test-only Python startup hook: block and record any outside network attempt.

Loaded only for the browser-test child processes because the fixture puts this folder on PYTHONPATH.
It matches the pytest network block in tests/conftest.py and also refuses non-loopback sockets.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path


def _write(path_env: str, text: str) -> None:
    target = os.environ.get(path_env)
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def _record(text: str) -> None:
    _write("CHAVANNI_OFFLINE_ATTEMPTS", text)


marker = os.environ.get("CHAVANNI_TEST_HOOKS_MARKER")
if marker:
    Path(marker).write_text("ready", encoding="utf-8")

try:
    import httpx

    def _blocked_sync(self, request):  # noqa: ANN001
        _record(f"httpx {request.method} {request.url}")
        raise httpx.ConnectError("Network access is disabled in browser tests.", request=request)

    async def _blocked_async(self, request):  # noqa: ANN001
        _record(f"httpx {request.method} {request.url}")
        raise httpx.ConnectError("Network access is disabled in browser tests.", request=request)

    httpx.HTTPTransport.handle_request = _blocked_sync
    httpx.AsyncHTTPTransport.handle_async_request = _blocked_async
except Exception:
    pass


def _allowed(address):  # noqa: ANN001
    if not isinstance(address, tuple) or not address:
        return True
    host = address[0]
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    return isinstance(host, str) and host.startswith("127.")


_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex


def _guard_connect(self, address):  # noqa: ANN001
    if not _allowed(address):
        _record(f"socket {address!r}")
        raise OSError(f"Network access is disabled in browser tests: {address!r}")
    return _orig_connect(self, address)


def _guard_connect_ex(self, address):  # noqa: ANN001
    if not _allowed(address):
        _record(f"socket {address!r}")
        raise OSError(f"Network access is disabled in browser tests: {address!r}")
    return _orig_connect_ex(self, address)


socket.socket.connect = _guard_connect
socket.socket.connect_ex = _guard_connect_ex
