"""Refuse unauthenticated requests and oversized bodies before reading them (#169).

This is one pure ASGI middleware in front of the web app (and the standalone HTTP MCP app).
Authentication is checked from the session cookie against the real database before the body is
touched. Sign-in routes may be called without a session, but their bodies are capped at a few KB.
Every other route has a limit chosen by kind, counted from Content-Length when present and from the
bytes that actually arrive (including chunked bodies with no Content-Length). MCP over HTTP does
its own Bearer check inside this middleware; its body is still limited by the counting receive.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_ro
from chavanni.web.auth import hash_session_id, session_cookie_name

SIGNIN_REQUEST_LIMIT = 16 * 1024
JSON_REQUEST_LIMIT = 4 * 1024 * 1024
# A 50 MiB statement file plus multipart overhead (existing endpoint cap is 50 * 1024 * 1024).
IMPORT_REQUEST_LIMIT = 54_000_000
# The encrypted full backup allows up to 2 GiB of payload; a restore upload needs room for its
# container header and chunk framing too.
RESTORE_REQUEST_LIMIT = 2 * 1024 * 1024 * 1024 + 16 * 1024 * 1024
_REREAD_RE = re.compile(r"^/api/imports/[^/]+/reread$")


def request_limit(method: str, path: str) -> int:
    """The body limit for one route kind, in bytes."""
    if path.startswith("/api/auth/"):
        return SIGNIN_REQUEST_LIMIT
    if path in ("/api/imports/preview", "/api/imports/mapping/plan") or _REREAD_RE.match(path):
        return IMPORT_REQUEST_LIMIT
    if path.startswith("/api/backup/restore") or path.startswith("/api/restore"):
        return RESTORE_REQUEST_LIMIT
    if path == "/mcp" or path.startswith("/mcp/"):
        return JSON_REQUEST_LIMIT
    if path.startswith("/api/"):
        return JSON_REQUEST_LIMIT
    return JSON_REQUEST_LIMIT


def _headers_dict(scope: dict[str, Any]) -> dict[bytes, bytes]:
    out: dict[bytes, bytes] = {}
    for key, value in scope.get("headers", []):
        k = bytes(key).lower()
        if k not in out:
            out[k] = bytes(value)
    return out


def _session_cookie(headers: dict[bytes, bytes], name: str) -> str | None:
    raw = headers.get(b"cookie")
    if not raw:
        return None
    for part in raw.decode("latin1").split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key == name:
            return value.strip()
    return None


def _session_status(config: Config, headers: dict[bytes, bytes]) -> tuple[int, str | None] | None:
    """(error_status, error_message) when the request has no valid full session, else None."""
    token = _session_cookie(headers, session_cookie_name(config))
    if not token:
        return 401, "Authentication required."
    try:
        conn = connect_ro(config.db_path)
    except Exception:  # noqa: BLE001 - a missing database cannot authenticate anyone
        return 401, "Authentication required."
    try:
        row = conn.execute(
            "SELECT scope, expires_at FROM sessions WHERE token_hash = ?",
            (hash_session_id(token),),
        ).fetchone()
    except Exception:  # noqa: BLE001
        row = None
    finally:
        conn.close()
    if row is None or str(row["expires_at"]) <= datetime.now(UTC).isoformat():
        return 401, "Authentication required."
    if str(row["scope"]) != "full":
        return 403, "Recovery session may only register a new passkey."
    return None


def _needs_session(path: str) -> bool:
    if path == "/api" or path.startswith("/api/"):
        if path == "/api/health" or path.startswith("/api/auth/"):
            return False
        if path == "/mcp" or path.startswith("/mcp/"):
            return False
        return True
    return False


async def _send_json(
    send: Callable[[dict[str, Any]], Awaitable[None]],
    status: int,
    detail: str,
    *,
    close: bool = False,
) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if close:
        headers.append((b"connection", b"close"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _mcp_token_valid(config: Config, headers: dict[bytes, bytes]) -> bool:
    auth = headers.get(b"authorization", b"").decode("latin1")
    if not auth.lower().startswith("bearer "):
        return False
    token = auth[7:].strip()
    if not token:
        return False
    try:
        from chavanni.core.settings import check_mcp_token_ro, get_app_settings

        conn = connect_ro(config.db_path)
        try:
            if get_app_settings(conn).get("mcp_http_enabled", "true") != "true":
                return False
            return check_mcp_token_ro(conn, token) is not None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return False


class RequestLimitsMiddleware:
    """Authenticate first, then enforce the route's body limit before reading the body."""

    def __init__(self, app: Any, config: Config, *, require_session: bool = True) -> None:
        self.app = app
        self.config = config
        self.require_session = require_session

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "") or "/"
        method = str(scope.get("method", "GET")).upper()
        headers = _headers_dict(scope)

        if self.require_session and method != "HEAD" and _needs_session(path):
            refused = _session_status(self.config, headers)
            if refused is not None:
                status, detail = refused
                await _send_json(send, status, detail or "Authentication required.", close=True)
                return

        limit = request_limit(method, path)
        raw_cl = headers.get(b"content-length")
        if raw_cl is not None and path != "/mcp" and not path.startswith("/mcp/"):
            try:
                declared = int(raw_cl.decode("ascii").strip())
            except (ValueError, UnicodeDecodeError):
                await _send_json(send, 400, "Invalid Content-Length header.", close=True)
                return
            if declared < 0:
                await _send_json(send, 400, "Invalid Content-Length header.", close=True)
                return
            if declared > limit:
                await _send_json(send, 413, "Request body is too large.", close=True)
                return

        if path == "/mcp" or path.startswith("/mcp/"):
            # The inner Bearer middleware checks the token before reading the body; only read the
            # body here once the token is known to be valid, so an unauthenticated MCP request is
            # still refused without touching its body.
            if not _mcp_token_valid(self.config, headers):
                await self.app(scope, receive, send)
                return

        # Read the body while counting the bytes that actually arrive, up to the route's limit.
        # A body with no Content-Length (chunked) is counted the same way; a body larger than the
        # limit is refused before the app ever sees its first byte.
        chunks: list[bytes] = []
        received = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                break
            if message.get("type") != "http.request":
                continue
            body = message.get("body", b"") or b""
            received += len(body)
            if received > limit:
                await _send_json(send, 413, "Request body is too large.", close=True)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break

        index = 0

        async def replay_receive() -> dict[str, Any]:
            nonlocal index
            if index < len(chunks):
                body = chunks[index]
                index += 1
                return {
                    "type": "http.request",
                    "body": body,
                    "more_body": index < len(chunks) or (not chunks),
                }
            if index == 0 and not chunks:
                index = 1
                return {"type": "http.request", "body": b"", "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)
