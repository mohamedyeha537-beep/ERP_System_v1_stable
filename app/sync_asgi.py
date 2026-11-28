"""ASGI splitter: /api/sync bypasses Session + BaseHTTPMiddleware body bugs."""
from __future__ import annotations

from starlette.types import ASGIApp, Receive, Scope, Send


class SyncApiDispatch:
    """يوجّه /api/sync إلى تطبيق خفيف بلا SessionMiddleware.

    طبقات BaseHTTPMiddleware (@app.middleware + Session) مع CSRF replay
    كانت تسبب FastAPI 400 «There was an error parsing the body» على push.
    """

    def __init__(self, main: ASGIApp, sync_api: ASGIApp) -> None:
        self.main = main
        self.sync_api = sync_api

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            # lifespan يُمرَّر لـ main فقط. sync_api لا يملك startup/shutdown —
            # إن أضفت lifespan على sync_api يجب توصيله هنا صراحةً.
            await self.main(scope, receive, send)
            return
        if scope["type"] == "http":
            path = scope.get("path") or ""
            method = (scope.get("method") or "").upper()
            # الدفع والسحب فقط يتجاوزان الجلسة. حالة الواجهة تبقى على التطبيق الرئيسي.
            if path.startswith("/api/sync") and method in {"POST", "PUT", "PATCH"}:
                await self.sync_api(scope, receive, send)
                return
        await self.main(scope, receive, send)
