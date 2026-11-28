"""CSRF ASGI replay must return http.disconnect after body (BaseHTTPMiddleware)."""
from __future__ import annotations

import asyncio

from app.csrf import _replay_receive


def test_csrf_replay_receive_returns_disconnect_after_body() -> None:
    async def _run() -> None:
        receive = _replay_receive(b'{"ok":true}')
        first = await receive()
        assert first["type"] == "http.request"
        assert first["body"] == b'{"ok":true}'
        assert first.get("more_body") is False
        second = await receive()
        assert second["type"] == "http.disconnect"

    asyncio.run(_run())
