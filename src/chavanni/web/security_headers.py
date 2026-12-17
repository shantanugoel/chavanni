"""Browser security headers for every HTTP response (issues #31 and #73).

Pure ASGI, so it wraps the whole app: API routes, the single-page shell, built static files and the
mounted `/mcp` endpoint. A handler that sets one of these headers itself keeps its value, except
`Cache-Control` on API responses, which is always `no-store`.

Starlette answers an unhandled exception from its own outermost layer, outside every middleware, so
a 500 would carry no headers. `internal_error_response` is installed as the app's handler for
`Exception` and adds the same headers itself (`add_security_headers` is the one function both use).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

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


_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _strip_pan_keys_from_location(location: str) -> str:
    """Remove any case variant (including percent-encoded) of the `pan` query key from a Location."""
    parsed = urlsplit(location)
    if not parsed.query:
        return location
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    kept = [(k, v) for k, v in pairs if k.lower() != "pan"]
    if len(kept) == len(pairs):
        return location
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(kept), parsed.fragment))


class RedirectSafetyMiddleware:
    """Safety net for every redirect response emitted by the app.

    Strips any case variant of a `pan` query key from `Location`, and ensures every redirect has
    `Cache-Control: no-store` (handlers may already set it; this also covers framework responses).
    """

    def __init__(self, app: Any, config: Config | None = None) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_redirect_safety(message: dict) -> None:
            if message["type"] == "http.response.start":
                status = int(message.get("status", 200))
                if status in _REDIRECT_STATUSES:
                    headers: list[tuple[bytes, bytes]] = []
                    for key, value in message.get("headers", []):
                        lower = key.lower()
                        if lower == b"cache-control":
                            continue
                        if lower == b"location":
                            location = value.decode("latin-1")
                            value = _strip_pan_keys_from_location(location).encode("latin-1")
                        headers.append((key, value))
                    headers.append((b"cache-control", b"no-store"))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_redirect_safety)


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
