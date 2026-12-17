"""Browser security headers for every HTTP response (issues #31 and #73).

Pure ASGI, so it wraps the whole app: API routes, the single-page shell, built static files and the
mounted `/mcp` endpoint. A handler that sets one of these headers itself keeps its value, except
`Cache-Control` on API responses, which is always `no-store`.

Starlette answers an unhandled exception from its own outermost layer, outside every middleware, so
a 500 would carry no headers. `internal_error_response` is installed as the app's handler for
`Exception` and adds the same headers itself (`add_security_headers` is the one function both use).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote_to_bytes

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from chavanni.core.config import Config

# The built app is same-origin only: one script bundle, one stylesheet, self-hosted fonts and
# `fetch` to its own API. Charts (ECharts) and the UI write inline `style` attributes, so those (and
# only those) are allowed with `style-src-attr 'unsafe-inline'`; `<style>` elements and style
# sheets must come from the app itself (`style-src 'self'`). Scripts never get 'unsafe-inline'.
# `data:` covers small inlined images and fonts.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "style-src-attr 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)

_STATIC_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode("ascii")),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    # Sends the Referer only to the same origin; nothing about this app's URLs reaches another site.
    (b"referrer-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
)

_NO_STORE_PREFIXES = ("/api/", "/mcp")


def add_security_headers(headers: list[tuple[bytes, bytes]], path: str) -> list[tuple[bytes, bytes]]:
    """`headers` plus the security headers a response for `path` must carry.

    A header the handler already set keeps its value; `Cache-Control` on `/api` and `/mcp` is
    always `no-store`.
    """
    out = list(headers)
    present = {k.lower() for k, _ in out}
    for name, value in _STATIC_HEADERS:
        if name not in present:
            out.append((name, value))
    if path == "/api" or any(path.startswith(p) for p in _NO_STORE_PREFIXES):
        out = [(k, v) for k, v in out if k.lower() != b"cache-control"]
        out.append((b"cache-control", b"no-store"))
    return out


async def internal_error_response(request: Request, exc: Exception) -> Response:
    """Answer an unhandled exception with a plain 500 that still carries the security headers.

    Starlette sends the response and then re-raises, so the traceback still reaches the server log.
    Nothing about the error is shown to the browser.
    """
    response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
    response.raw_headers = add_security_headers(list(response.raw_headers), request.url.path)
    return response


MAX_PERCENT_DECODE_ROUNDS = 8
_QUERY_SEPARATOR = re.compile(rb"[&;]")
_PAN_SHAPED = re.compile(rb"[A-Za-z]{5}[0-9]{4}[A-Za-z]")
_PAN_KEY_JUNK = b"[]\x00;\t\n\r\v\f "


def _decode_query_part(raw: bytes) -> tuple[bytes, bool]:
    """Percent-decode a key or value up to the cap; flag a value that still changes."""
    value = raw.replace(b"+", b" ")
    for _ in range(MAX_PERCENT_DECODE_ROUNDS):
        if b"%" not in value:
            return value, False
        decoded = unquote_to_bytes(value)
        if decoded == value:
            return value, False
        value = decoded
    if b"%" in value and unquote_to_bytes(value) != value:
        return value, True
    return value, False


def _is_normalized_pan_key(decoded: bytes) -> bool:
    return decoded.lower().translate(None, _PAN_KEY_JUNK) == b"pan"


def _is_pan_query_key(key: bytes) -> bool:
    decoded, suspicious = _decode_query_part(key)
    return suspicious or _is_normalized_pan_key(decoded)


def _has_forbidden_query(query: bytes) -> bool:
    if not query:
        return False
    for field in _QUERY_SEPARATOR.split(query):
        key, _separator, value = field.partition(b"=")
        decoded_key, key_suspicious = _decode_query_part(key)
        decoded_value, value_suspicious = _decode_query_part(value)
        if (
            key_suspicious
            or value_suspicious
            or _is_normalized_pan_key(decoded_key)
            or _PAN_SHAPED.search(decoded_key) is not None
            or _PAN_SHAPED.search(decoded_value) is not None
        ):
            return True
    return False


class RejectPanQueryMiddleware:
    """Refuse PAN query keys or values before routing, authentication or any PAN lookup."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            query = scope.get("query_string", b"")
            if _has_forbidden_query(query):
                response = PlainTextResponse(
                    "PAN query parameters are not accepted. Use pan_id.",
                    status_code=400,
                    headers={"Cache-Control": "no-store"},
                )
                if scope.get("method") == "HEAD":
                    async def send_headers_only(message: dict[str, Any]) -> None:
                        if message["type"] == "http.response.body":
                            message = {**message, "body": b""}
                        await send(message)

                    await response(scope, receive, send_headers_only)
                else:
                    await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app: Any, config: Config | None = None) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": add_security_headers(list(message.get("headers", [])), path)}
            await send(message)

        await self.app(scope, receive, send_with_headers)
