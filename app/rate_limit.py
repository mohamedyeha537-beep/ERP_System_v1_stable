"""Rate limiting بسيط في الذاكرة — Pure ASGI (بدون BaseHTTPMiddleware).



BaseHTTPMiddleware يستهلك/يلفّ الـ body وقد يكسر قراءة CSRF downstream.

"""

from __future__ import annotations



import time

from collections import defaultdict, deque

from dataclasses import dataclass



from starlette.datastructures import Headers

from starlette.responses import JSONResponse, PlainTextResponse

from starlette.types import ASGIApp, Receive, Scope, Send





@dataclass(frozen=True)

class RateRule:

    prefix: str

    methods: frozenset[str]

    max_hits: int

    window_seconds: int





_RULES: tuple[RateRule, ...] = (

    RateRule("/auth/login", frozenset({"POST"}), 20, 60),

    RateRule("/api/integration/", frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"}), 100, 3600),

    RateRule("/api/shop/", frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"}), 30, 60),

    RateRule("/api/messaging/", frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"}), 30, 60),

    RateRule("/api/hotel/housekeeping/done/", frozenset({"GET", "POST"}), 10, 3600),

)



_buckets: dict[str, deque[float]] = defaultdict(deque)





def reset_rate_limits_for_tests() -> None:

    """تفريغ عدادات rate limit في الاختبارات."""

    _buckets.clear()





def _client_ip(scope: Scope) -> str:

    headers = Headers(scope=scope)

    forwarded = (headers.get("x-forwarded-for") or "").split(",")[0].strip()

    if forwarded:

        return forwarded

    client = scope.get("client")

    if client and client[0]:

        return str(client[0])

    return "unknown"





def _bucket_key(scope: Scope, rule: RateRule) -> str:

    ip = _client_ip(scope)

    headers = Headers(scope=scope)

    api_key = (headers.get("x-api-key") or "").strip()

    if rule.prefix.startswith("/api/integration/") and api_key:

        return f"{rule.prefix}:key:{api_key[:16]}"

    return f"{rule.prefix}:ip:{ip}"





def _match_rule(method: str, path: str) -> RateRule | None:

    m = method.upper()

    for rule in _RULES:

        if path.startswith(rule.prefix) and m in rule.methods:

            return rule

    return None





def _is_limited(scope: Scope) -> RateRule | None:

    method = (scope.get("method") or "GET").upper()

    path = scope.get("path") or ""

    rule = _match_rule(method, path)

    if rule is None:

        return None

    now = time.monotonic()

    key = _bucket_key(scope, rule)

    hits = _buckets[key]

    cutoff = now - rule.window_seconds

    while hits and hits[0] < cutoff:

        hits.popleft()

    if len(hits) >= rule.max_hits:

        return rule

    hits.append(now)

    return None





class RateLimitMiddleware:

    def __init__(self, app: ASGIApp) -> None:

        self.app = app



    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:

        if scope["type"] != "http":

            await self.app(scope, receive, send)

            return

        rule = _is_limited(scope)

        if rule is not None:

            path = scope.get("path") or ""

            if path.startswith("/api/"):

                response = JSONResponse(

                    {"detail": "تم تجاوز حد الطلبات. حاول لاحقاً."},

                    status_code=429,

                )

            else:

                response = PlainTextResponse(

                    "تم تجاوز حد الطلبات. حاول لاحقاً.",

                    status_code=429,

                )

            await response(scope, receive, send)

            return

        await self.app(scope, receive, send)


