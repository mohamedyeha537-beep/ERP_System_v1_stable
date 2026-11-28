"""مراقبة أداء الطلبات — مدة الاستجابة ووقت/عدد استعلامات SQL وتشبّع الـ pool."""
from __future__ import annotations

import logging
import time
from contextvars import ContextVar

logger = logging.getLogger("pos.perf")

class SqlBucket:
    """كائن قابل للتغيير يُشارك بين مهمة الطلب وخيط الـ threadpool."""

    __slots__ = ("count", "ms")

    def __init__(self) -> None:
        self.count = 0
        self.ms = 0.0


# دلو الطلب الحالي. BaseHTTPMiddleware كان يفقد الـ ContextVar في الخيط
# فيُسجَّل db_query_count=0 بينما عداد الـ pool (قاموس عام) يزيد.
_sql_bucket: ContextVar[SqlBucket | None] = ContextVar("sql_bucket", default=None)

# إحصاءات تجميع الاتصالات (عملية واحدة)
_pool_checkout_wait_ms: ContextVar[float] = ContextVar("pool_checkout_wait_ms", default=0.0)
_pool_stats: dict[str, float | int] = {
    "checkouts": 0,
    "checkins": 0,
    "checkout_timeouts": 0,
    "last_checkout_wait_ms": 0.0,
    "max_checkout_wait_ms": 0.0,
}

SLOW_REQUEST_SECONDS = 1.0


def enable_sql_query_counting() -> SqlBucket:
    """للاختبارات والمسارات المتزامنة: دلو جديد على السياق الحالي."""
    bucket = SqlBucket()
    _sql_bucket.set(bucket)
    return bucket


def get_sql_query_count() -> int:
    bucket = _sql_bucket.get()
    return int(bucket.count) if bucket is not None else 0


def get_sql_total_ms() -> float:
    bucket = _sql_bucket.get()
    return float(bucket.ms) if bucket is not None else 0.0


def get_pool_stats_snapshot() -> dict[str, float | int]:
    return dict(_pool_stats)


def _bump_sql(duration_ms: float) -> None:
    bucket = _sql_bucket.get()
    if bucket is None:
        return
    bucket.count += 1
    bucket.ms += max(0.0, duration_ms)


class PhaseTimer:
    """نقاط توقيت آمنة داخل مسار بطيء — بدون PII."""

    def __init__(self, route: str) -> None:
        self.route = route
        self._last = time.perf_counter()
        self.parts: list[tuple[str, float]] = []

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        self.parts.append((name, (now - self._last) * 1000.0))
        self._last = now

    def finish(self) -> None:
        if not self.parts:
            return
        detail = " ".join(f"{name}={ms:.1f}" for name, ms in self.parts)
        logger.info("phase_timing route=%s %s", self.route, detail)


def install_sqlalchemy_query_counter(engine) -> None:
    """يربط عدّاد الاستعلامات + زمن التنفيذ + مراقبة pool بمحرك SQLAlchemy."""
    from sqlalchemy import event

    if getattr(engine, "_pos_perf_query_counter_v3", False):
        return

    @event.listens_for(engine, "before_cursor_execute")
    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        context._pos_sql_start = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _after_cursor_execute(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        start = getattr(context, "_pos_sql_start", None)
        if start is None:
            _bump_sql(0.0)
            return
        _bump_sql((time.perf_counter() - start) * 1000.0)

    pool = getattr(engine, "pool", None)
    if pool is not None and not getattr(pool, "_pos_perf_pool_hooks", False):

        @event.listens_for(pool, "checkout")
        def _on_checkout(dbapi_conn, connection_record, connection_proxy):  # noqa: ARG001
            _pool_stats["checkouts"] = int(_pool_stats["checkouts"]) + 1
            try:
                checked = int(pool.checkedout()) if hasattr(pool, "checkedout") else 0
                size = int(pool.size()) if hasattr(pool, "size") else 0
                overflow = int(pool.overflow()) if hasattr(pool, "overflow") else 0
                # كل اتصالات الأساس مستخدمة + overflow نشط → ضغط على الـ pool
                if size and checked >= size and overflow >= max(1, size // 2):
                    logger.warning(
                        "db_pool_pressure checkedout=%s size=%s overflow=%s",
                        checked,
                        size,
                        overflow,
                    )
            except Exception:
                pass

        @event.listens_for(pool, "checkin")
        def _on_checkin(dbapi_conn, connection_record):  # noqa: ARG001
            _pool_stats["checkins"] = int(_pool_stats["checkins"]) + 1

        pool._pos_perf_pool_hooks = True  # type: ignore[attr-defined]

    engine._pos_perf_query_counter_v3 = True  # type: ignore[attr-defined]


def _pool_status_fragment(engine=None) -> str:
    try:
        from infra.db import get_engine

        eng = engine or get_engine()
        pool = getattr(eng, "pool", None)
        if pool is None:
            return "pool=n/a"
        checkedout = pool.checkedout() if hasattr(pool, "checkedout") else "?"
        overflow = pool.overflow() if hasattr(pool, "overflow") else "?"
        size = pool.size() if hasattr(pool, "size") else "?"
        return (
            f"pool_checkedout={checkedout} pool_overflow={overflow} "
            f"pool_size={size} pool_checkouts={_pool_stats['checkouts']} "
            f"pool_max_wait_ms={_pool_stats['max_checkout_wait_ms']}"
        )
    except Exception:
        return "pool=err"


class PerformanceMiddleware:
    """ASGI خالص — نفس سياق الطلب يصل إلى خيط DBSession، فيُعدّ SQL فعلاً."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        method = scope.get("method") or "?"
        bucket = SqlBucket()
        token = _sql_bucket.set(bucket)
        start = time.perf_counter()
        status_holder = {"code": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["code"] = int(message.get("status") or 500)
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                headers = list(message.get("headers") or [])
                headers.append(
                    (b"x-response-time-ms", f"{elapsed_ms:.1f}".encode("ascii"))
                )
                headers.append(
                    (b"x-response-time", f"{elapsed_ms:.1f}ms".encode("ascii"))
                )
                headers.append(
                    (b"x-db-query-count", str(bucket.count).encode("ascii"))
                )
                message = {**message, "headers": headers}
            await send(message)

        err: BaseException | None = None
        try:
            await self.app(scope, receive, send_wrapper)
        except BaseException as exc:
            err = exc
            raise
        finally:
            elapsed = time.perf_counter() - start
            qcount = bucket.count
            qms = bucket.ms
            _sql_bucket.reset(token)
            ms = round(elapsed * 1000.0, 1)
            status = status_holder["code"]
            py_ms = max(0.0, ms - qms)
            if not path.startswith("/static") and not path.startswith("/uploads"):
                log_fn = logger.warning if elapsed >= SLOW_REQUEST_SECONDS else logger.info
                log_fn(
                    "request method=%s path=%s status=%s total_ms=%.1f "
                    "db_query_count=%s db_total_ms=%.1f py_ms=%.1f %s",
                    method,
                    path,
                    status,
                    ms,
                    qcount,
                    round(qms, 1),
                    round(py_ms, 1),
                    _pool_status_fragment() if elapsed >= SLOW_REQUEST_SECONDS else "",
                )
            if err is None and elapsed >= SLOW_REQUEST_SECONDS and not path.startswith("/static"):
                logger.warning(
                    "slow_request method=%s path=%s status=%s total_ms=%.1f "
                    "db_query_count=%s db_total_ms=%.1f",
                    method,
                    path,
                    status,
                    ms,
                    qcount,
                    round(qms, 1),
                )
