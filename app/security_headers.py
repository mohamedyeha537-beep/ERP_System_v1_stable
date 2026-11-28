"""رؤوس أمنية HTTP — Pure ASGI (بدون BaseHTTPMiddleware حتى لا يُكسر POST body)."""
from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send


def _scope_is_https(scope: Scope) -> bool:
    if scope.get("scheme") == "https":
        return True
    headers = {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in (scope.get("headers") or [])
    }
    forwarded = (headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return forwarded == "https"


class SecurityHeadersMiddleware:
    """يضيف رؤوس HTTP الأمنية على كل الاستجابات."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        is_https = _scope_is_https(scope)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"SAMEORIGIN"),
                        (b"referrer-policy", b"strict-origin-when-cross-origin"),
                        (b"x-xss-protection", b"0"),
                        (
                            b"permissions-policy",
                            b"geolocation=(), microphone=(), camera=()",
                        ),
                        (
                            b"content-security-policy",
                            (
                                b"default-src 'self'; "
                                b"script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                                b"style-src 'self' 'unsafe-inline'; "
                                b"img-src 'self' data: https:; "
                                b"font-src 'self' data:; "
                                b"connect-src 'self'; "
                                b"frame-ancestors 'self'; "
                                b"base-uri 'self'; "
                                b"form-action 'self';"
                            ),
                        ),
                    ]
                )
                if is_https:
                    headers.append(
                        (
                            b"strict-transport-security",
                            b"max-age=63072000; includeSubDomains; preload",
                        )
                    )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
