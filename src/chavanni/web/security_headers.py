"""Browser security headers for every HTTP response (issue #31).

Pure ASGI, so it wraps the whole app: API routes, the single-page shell, built static files and the
mounted `/mcp` endpoint. A handler that sets one of these headers itself keeps its value, except
`Cache-Control` on API responses, which is always `no-store`.
"""

from __future__ import annotations

from typing import Any

from chavanni.core.config import Config

# The built app is same-origin only: one script bundle, one stylesheet, self-hosted fonts and
# `fetch` to its own API. Charts (ECharts) and the UI set inline `style` attributes, which needs
# 'unsafe-inline' for styles (not for scripts). `data:` covers small inlined images and fonts.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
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


class SecurityHeadersMiddleware:
    def __init__(self, app: Any, config: Config | None = None) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        no_store = path == "/api" or any(path.startswith(p) for p in _NO_STORE_PREFIXES)

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                for name, value in _STATIC_HEADERS:
                    if name not in present:
                        headers.append((name, value))
                if no_store:
                    headers = [(k, v) for k, v in headers if k.lower() != b"cache-control"]
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
