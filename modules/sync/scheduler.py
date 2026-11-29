from __future__ import annotations

import logging
import threading
import time

from infra.background import with_db
from infra.config import get_settings
from modules.sync import client
from modules.sync.service import get_sync_status

log = logging.getLogger("sync.scheduler")

_scheduler_thread: threading.Thread | None = None
_stop_event = threading.Event()

# عند انقطاع الإنترنت أو وجود أحداث معلّقة نعيد المحاولة بسرعة أكبر.
# وحتى في الهدوء لا ننتظر أكثر من 20 ثانية حتى تصل وجبة اللايف قبل المغادرة.
_OFFLINE_RETRY_SECONDS = 2
_IDLE_MAX_SECONDS = 3
# إعادة دفع لوحة الشقق من المحلي إلى اللايف. الموظفون يعملون على المحلي.
_FRONT_DESK_PUSH_SECONDS = 600
_last_front_desk_push = 0.0
_wake_event = threading.Event()


def request_sync_soon() -> None:
    """يوقظ دورة المزامنة فور حفظ معاملة محلية."""
    _wake_event.set()


def _wait(delay: float) -> None:
    end = time.monotonic() + delay
    while not _stop_event.is_set():
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        if _wake_event.wait(timeout=min(0.3, remaining)):
            _wake_event.clear()
            return


def _sync_loop():
    while not _stop_event.is_set():
        settings = get_settings()
        if not settings.sync_enabled:
            time.sleep(max(settings.sync_interval_seconds, 10))
            continue

        need_fast_retry = False
        try:
            with with_db() as db:
                status = get_sync_status(db)
                need_fast_retry = (not status.get("online")) or int(status.get("pending_count") or 0) > 0

                global _last_front_desk_push
                now_m = time.monotonic()
                if now_m - _last_front_desk_push >= _FRONT_DESK_PUSH_SECONDS:
                    from modules.sync.service import queue_hotel_front_desk

                    queued = queue_hotel_front_desk(db)
                    _last_front_desk_push = now_m
                    if queued:
                        need_fast_retry = True
                        log.info("queued local front desk for live: %s rows", queued)

                # الدفع أولاً حتى تصل الذمة قبل أن يطول السحب.
                pushed, err_push = client.push_pending(db)
                if err_push:
                    need_fast_retry = True
                    log.warning("scheduled push failed: %s", err_push)
                elif pushed:
                    log.info("scheduled push ok: %s events", pushed)

                if settings.sync_pull_enabled:
                    if settings.desktop_bootstrap:
                        boot_count, err_boot = client.pull_bootstrap(db)
                        if err_boot:
                            need_fast_retry = True
                            log.warning("desktop bootstrap failed: %s", err_boot)
                        elif boot_count:
                            log.info("desktop bootstrap rows: %s", boot_count)
                    pulled, err_pull = client.pull_remote(db)
                    if err_pull:
                        need_fast_retry = True
                        log.warning("scheduled pull failed: %s", err_pull)
                    elif pulled:
                        log.info("scheduled pull ok: %s events", pulled)
        except Exception as exc:
            need_fast_retry = True
            log.warning("scheduled sync cycle failed: %s", exc)

        idle = min(max(settings.sync_interval_seconds, 10), _IDLE_MAX_SECONDS)
        delay = _OFFLINE_RETRY_SECONDS if need_fast_retry else idle
        _wait(delay)


def start_scheduler() -> threading.Thread | None:
    global _scheduler_thread
    if _scheduler_thread is not None and _scheduler_thread.is_alive():
        return _scheduler_thread
    _stop_event.clear()
    _scheduler_thread = threading.Thread(target=_sync_loop, name="sync-scheduler", daemon=True)
    _scheduler_thread.start()
    return _scheduler_thread


def stop_scheduler() -> None:
    _stop_event.set()
