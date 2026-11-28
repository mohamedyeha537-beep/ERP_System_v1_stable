"""توليد صور QR كـ PNG bytes / data-URI."""
from __future__ import annotations

import base64
import io


def qr_png_bytes(url: str, *, scale: int = 6) -> bytes:
    import segno

    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=scale, border=2)
    return buf.getvalue()


def qr_data_uri(url: str, *, scale: int = 5) -> str:
    raw = qr_png_bytes(url, scale=scale)
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{b64}"
