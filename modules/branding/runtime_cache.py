"""كاش هوية الواجهة حسب وضع العرض (مطعم/فندق) — يُمسح عند تبديل الوضع."""
from __future__ import annotations

import time

_BRAND_CACHE: dict[str, tuple[float, dict]] = {}
_BRAND_CACHE_TTL = 180.0


def invalidate_request_brand_cache() -> None:
    _BRAND_CACHE.clear()


def brand_cache_get(key: str) -> dict | None:
    hit = _BRAND_CACHE.get(key)
    if not hit:
        return None
    ts, brand = hit
    if (time.monotonic() - ts) >= _BRAND_CACHE_TTL:
        _BRAND_CACHE.pop(key, None)
        return None
    return brand


def brand_cache_set(key: str, brand: dict) -> None:
    _BRAND_CACHE[key] = (time.monotonic(), brand)
