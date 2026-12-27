from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session as ORMSession

from app.security_utils import hmac_sha256_hex
from infra.config import get_settings
from modules.sync.models import SyncIncomingEvent
from modules.sync.schemas import SyncPullIn, SyncPushIn
from modules.sync.service import (
    apply_remote_event,
    apply_room_price_only,
    get_or_create_sync_state,
    get_pending_events,
    get_site_id,
    mark_events_sent,
    replay_unlinked_room_charges,
    retry_unapplied_incoming_events,
    update_sync_state,
)

log = logging.getLogger("sync.client")

# دفعة قصيرة حتى يعود السحب خلال ثوانٍ ولا تبقى وجبة اللايف خلف مئات الأحداث.
_PUSH_CYCLE_LIMIT = 40
# مؤشر قديم نصي. «~» يأتي بعد كل معرّف، فيُرجع السيرفر غير المحدَّث صفحة فارغة ولا يعيد السجل العالق.
_LEGACY_CURSOR_SENTINEL = "~"


def _parse_row_cursor(token: str | None) -> int | None:
    if not token or not str(token).startswith("id:"):
        return None
    try:
        return int(str(token)[3:])
    except ValueError:
        return None


_TIME_EVENT_ID = re.compile(r"^20\d{12}")
_CATCHUP_HOURS = 36
_OLD_SALE_MINUTES = 20
_SALE_CATCHUP_TABLES = frozenset({"sales", "sale_payments"})


def is_time_ordered_event_id(event_id: str | None) -> bool:
    """معرّف يبدأ بالتاريخ. المعرّفات القديمة t-… تأتي بعده أبجدياً ولا تُعاد تطبيقها."""
    return bool(_TIME_EVENT_ID.match(str(event_id or "")))


def legacy_pull_cursor(stored: str | None, *, now: datetime) -> str:
    """مؤشر السحب من سيرفر ما زال يقارن المعرّف نصياً.

    المؤشر t-… أعلى من كل معرّف بتاريخ، فيُخفي السعر والمغادرة الجديدة.
    نبدأ من آخر 36 ساعة، ثم نتابع من آخر معرّف زمني وصل.
    """
    token = str(stored or "")
    if token.startswith("ts:"):
        token = token[3:]
    if is_time_ordered_event_id(token):
        return token
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    floor = now.astimezone(timezone.utc) - timedelta(hours=_CATCHUP_HOURS)
    return floor.strftime("%Y%m%d%H%M%S%f")


def snapshot_burst_ids(events: list[dict[str, Any]]) -> set[str]:
    """لقطة جماعية للشقق أو الحجوزات في نفس الثانية. لا تُطبَّق حتى لا تمسح المحلي."""
    counts: dict[tuple[str, str], int] = {}
    for ev in events:
        table = str(ev.get("table_name") or "")
        if table not in ("hotel_rooms", "hotel_bookings"):
            continue
        stamp = str(ev.get("source_updated_at") or "")[:19]
        key = (table, stamp)
        counts[key] = counts.get(key, 0) + 1
    limits = {"hotel_rooms": 8, "hotel_bookings": 12}
    burst = {key for key, count in counts.items() if count >= limits[key[0]]}
    if not burst:
        return set()
    return {
        str(ev.get("event_id") or "")
        for ev in events
        if (str(ev.get("table_name") or ""), str(ev.get("source_updated_at") or "")[:19]) in burst
    }


def skip_old_catchup_sale(event: dict[str, Any], *, now: datetime) -> bool:
    """طلب جديد أقدم من 20 دقيقة في جولة اللحاق لا يُنشأ مرة ثانية.

    تعديل فاتورة موجودة (تسوية أو مبلغ) يمر حتى لو كان أقدم، حتى لا يبقى فرق بين السيرفرين.
    """
    if str(event.get("table_name") or "") not in _SALE_CATCHUP_TABLES:
        return False
    action = str(event.get("action") or "").strip().lower()
    if action in ("update", "delete"):
        return False
    raw = str(event.get("source_updated_at") or "").replace("Z", "+00:00")
    try:
        src = datetime.fromisoformat(raw)
    except Exception:
        return True
    if src.tzinfo is None:
        src = src.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc) - src.astimezone(timezone.utc) > timedelta(minutes=_OLD_SALE_MINUTES)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj)} is not JSON serializable")


# Cloudflare Browser Integrity Check يحظر التوقيع الافتراضي Python-urllib (خطأ 1010).
_SYNC_USER_AGENT = "POS2-SyncClient/1.0 (+https://baytak.baytak.ly)"


def _is_transport_error(exc: BaseException) -> bool:
    """أخطاء شبكة/DNS/مهلة — ليست ردّ سيرفر (HTTP 4xx/5xx)."""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, (TimeoutError, OSError, urllib.error.URLError)):
        return True
    msg = str(exc).lower()
    return (
        "timed out" in msg
        or "getaddrinfo failed" in msg
        or "name or service not known" in msg
        or "network is unreachable" in msg
        or "failed to establish" in msg
    )


def _http_post(
    url: str,
    payload: dict[str, Any],
    api_key: str,
    timeout: int = 8,
) -> dict[str, Any] | None:
    data = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": _SYNC_USER_AGENT,
        "X-Sync-API-Key": api_key,
        "X-Sync-Signature": f"sha256={hmac_sha256_hex(api_key, data)}",
    }
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        if not body:
            return None
        return json.loads(body)


def _base_url() -> str | None:
    settings = get_settings()
    url = (settings.online_sync_url or "").rstrip("/")
    if not url:
        return None
    return url


def push_pending(db: ORMSession) -> tuple[int, str | None]:
    """يدفع الأحداث المعلّقة إلى السيرفر المركزي.

    يُرجع (عدد المؤكدة، رسالة الخطأ إن وجدت).
    عند فشل الشبكة تبقى الأحداث معلّقة ويُعاد دفعها تلقائياً عند عودة الإنترنت.
    """
    settings = get_settings()
    if not settings.sync_enabled:
        return 0, None
    base = _base_url()
    if not base or not settings.online_sync_api_key:
        return 0, "sync not configured"

    events = get_pending_events(db, limit=min(settings.sync_batch_size, _PUSH_CYCLE_LIMIT))
    if not events:
        # لا أحداث للدفع — نبض اتصال خفيف حتى تتحدث حالة «متصل» في الواجهة
        try:
            ping = SyncPullIn(
                last_event_id=None,
                limit=1,
                site_id=get_site_id(),
            )
            _http_post(
                f"{base}/api/sync/pull",
                ping.model_dump(mode="json"),
                settings.online_sync_api_key,
            )
            update_sync_state(db, is_online=True, last_error=None)
            db.commit()
            return 0, None
        except Exception as exc:
            update_sync_state(
                db,
                is_online=False,
                last_error=str(exc)[:500],
            )
            db.rollback()
            return 0, str(exc)

    def _payload_for(batch: list) -> dict:
        return SyncPushIn(
            events=[
                {
                    "event_id": ev.event_id,
                    "site_id": ev.site_id,
                    "action": ev.action,
                    "table_name": ev.table_name,
                    "record_id": "" if ev.record_id in (None, "None") else ev.record_id,
                    "payload_json": ev.payload_json,
                    "source_updated_at": ev.source_updated_at,
                }
                for ev in batch
            ]
        ).model_dump(mode="json")

    def _apply_response(resp: dict | None) -> tuple[list[str], list[tuple[str, str, bool]]]:
        acked_ids: list[str] = []
        failed_ids: list[tuple[str, str, bool]] = []
        if resp and "results" in resp:
            for result in resp["results"]:
                eid = result.get("event_id")
                if result.get("applied"):
                    acked_ids.append(eid)
                else:
                    failed_ids.append((eid, result.get("message", "apply failed"), False))
        return acked_ids, failed_ids

    acked_total = 0
    first_error: str | None = None
    # دفعة من 100 حجز تتجاوز مهلة الاتصال ولا يُحفظ أي نجاح. أرسل مجموعات صغيرة وثبّت كل مجموعة.
    chunk_size = 5
    try:
        for start in range(0, len(events), chunk_size):
            chunk = events[start : start + chunk_size]
            try:
                resp = _http_post(
                    f"{base}/api/sync/push",
                    _payload_for(chunk),
                    settings.online_sync_api_key,
                    timeout=12,
                )
                acked, failed = _apply_response(resp)
            except Exception as batch_exc:
                # انقطاع النت: لا نعيد كل حدث على حدة (كان يجمّد اتصال DB دقائق).
                if _is_transport_error(batch_exc):
                    update_sync_state(
                        db,
                        is_online=False,
                        last_error=str(batch_exc)[:500],
                    )
                    db.commit()
                    return acked_total, str(batch_exc)
                log.warning("batch push failed (%s); retrying one by one", batch_exc)
                acked, failed = [], []
                for ev in chunk:
                    try:
                        resp = _http_post(
                            f"{base}/api/sync/push",
                            _payload_for([ev]),
                            settings.online_sync_api_key,
                            timeout=12,
                        )
                        one_acked, one_failed = _apply_response(resp)
                        acked.extend(one_acked)
                        failed.extend(one_failed)
                    except urllib.error.HTTPError as one_exc:
                        # 500 يعني هذا الحدث نفسه أسقط التطبيق. إيقافه يفتح الطريق لباقي الحجوزات.
                        crashed = int(getattr(one_exc, "code", 0) or 0) == 500
                        failed.append((ev.event_id, str(one_exc)[:500], crashed))
                    except Exception as one_exc:
                        if _is_transport_error(one_exc):
                            update_sync_state(
                                db,
                                is_online=False,
                                last_error=str(one_exc)[:500],
                            )
                            db.commit()
                            return acked_total, str(one_exc)
                        failed.append((ev.event_id, str(one_exc)[:500], False))

            mark_events_sent(db, acked, acked=True)
            for eid, msg, crashed in failed:
                mark_events_sent(db, [eid], error=msg[:500], park=crashed)
                if first_error is None:
                    first_error = msg
            acked_total += len(acked)
            update_sync_state(
                db,
                is_online=True,
                last_push_at=datetime.now(timezone.utc),
                last_error=None if acked else (first_error[:500] if first_error else None),
            )
            db.commit()
        return acked_total, None if acked_total or not first_error else first_error
    except Exception as exc:
        update_sync_state(
            db,
            is_online=False,
            last_error=str(exc)[:500],
        )
        db.rollback()
        return 0, str(exc)


def pull_remote(db: ORMSession) -> tuple[int, str | None]:
    """يسحب الأحداث الواردة من السيرفر المركزي ويطبقها محلياً (كل الصفحات حتى الاكتمال)."""
    settings = get_settings()
    base = _base_url()
    if not base or not settings.online_sync_api_key or not settings.sync_pull_enabled:
        return 0, None

    state = get_or_create_sync_state(db, get_site_id())
    last_id = state.last_event_id
    after_id = _parse_row_cursor(last_id)
    time_cursor = None if after_id is not None else legacy_pull_cursor(last_id, now=datetime.now(timezone.utc))
    applied_total = 0
    max_pages = 50

    db.info["_sync_processing"] = True
    try:
        linked = replay_unlinked_room_charges(db)
    finally:
        db.info["_sync_processing"] = False
    if linked:
        applied_total += linked
        db.commit()

    try:
        for _page in range(max_pages):
            if after_id is not None:
                pull = SyncPullIn(
                    last_event_id=_LEGACY_CURSOR_SENTINEL,
                    after_id=after_id,
                    limit=settings.sync_batch_size,
                    site_id=get_site_id(),
                )
            else:
                # السيرفر الحالي يقارن المعرّف نصياً. مؤشر زمني يُرجع السعر والمغادرة
                # دون المعرّفات القديمة t-… التي تسبقها أبجدياً كل التواريخ.
                pull = SyncPullIn(
                    last_event_id=time_cursor,
                    limit=settings.sync_batch_size,
                    site_id=get_site_id(),
                )
            resp = _http_post(
                f"{base}/api/sync/pull",
                pull.model_dump(mode="json"),
                settings.online_sync_api_key,
            )
            if not resp or "events" not in resp:
                break

            events = list(resp.get("events") or [])
            if not events:
                break

            if after_id is None:
                fresh: list[dict[str, Any]] = []
                stopped_on_legacy = False
                for ev_data in events:
                    if not is_time_ordered_event_id(str(ev_data.get("event_id") or "")):
                        stopped_on_legacy = True
                        break
                    fresh.append(ev_data)
                events = fresh
                if not events:
                    break
            else:
                stopped_on_legacy = False

            now_pull = datetime.now(timezone.utc)
            burst_ids = snapshot_burst_ids(events)
            db.info["_sync_processing"] = True
            try:
                for ev_data in events:
                    is_burst = str(ev_data.get("event_id") or "") in burst_ids
                    if is_burst and str(ev_data.get("table_name") or "") != "hotel_rooms":
                        log.info(
                            "skip snapshot burst %s %s",
                            ev_data.get("table_name"),
                            ev_data.get("record_id"),
                        )
                        continue
                    if after_id is None and skip_old_catchup_sale(ev_data, now=now_pull):
                        continue
                    existing = db.scalar(
                        select(SyncIncomingEvent).where(
                            SyncIncomingEvent.event_id == ev_data["event_id"]
                        )
                    )
                    if existing is not None and existing.applied_at is not None:
                        continue
                    ev = existing
                    if ev is None:
                        ev = SyncIncomingEvent(
                            event_id=ev_data["event_id"],
                            site_id=ev_data["site_id"],
                            action=ev_data["action"],
                            table_name=ev_data["table_name"],
                            record_id=ev_data["record_id"],
                            payload_json=ev_data["payload_json"],
                            source_updated_at=datetime.fromisoformat(
                                ev_data["source_updated_at"]
                            ),
                        )
                    try:
                        with db.begin_nested():
                            if existing is None:
                                db.add(ev)
                                db.flush()
                            if is_burst and ev.table_name == "hotel_rooms":
                                ok, msg = apply_room_price_only(db, ev)
                            else:
                                ok, msg = apply_remote_event(db, ev)
                            if ok:
                                ev.applied_at = datetime.now(timezone.utc)
                                ev.error = None
                                applied_total += 1
                            else:
                                ev.error = msg[:500]
                                log.warning(
                                    "incoming event %s failed: %s",
                                    ev.event_id,
                                    msg,
                                )
                            db.flush()
                    except Exception as ev_exc:
                        log.warning(
                            "incoming event %s raised: %s",
                            ev_data.get("event_id"),
                            ev_exc,
                        )
            finally:
                db.info["_sync_processing"] = False

            if after_id is not None:
                next_cursor = resp.get("next_cursor_id")
                if next_cursor is None:
                    break
                after_id = int(next_cursor)
                stored_cursor = f"id:{after_id}"
            else:
                stored_cursor = f"ts:{events[-1]['event_id']}"
                time_cursor = events[-1]["event_id"]
            # update_sync_state يعمل expire_all ويمسح last_event_id إن كُتب قبله.
            update_sync_state(
                db,
                is_online=True,
                last_pull_at=datetime.now(timezone.utc),
                last_error=None,
            )
            state = get_or_create_sync_state(db, get_site_id())
            state.last_event_id = stored_cursor
            db.commit()

            if stopped_on_legacy or not resp.get("has_more"):
                break

        retried = retry_unapplied_incoming_events(db)
        applied_total += retried
        if applied_total == 0:
            update_sync_state(
                db,
                is_online=True,
                last_pull_at=datetime.now(timezone.utc),
                last_error=None,
            )
            db.commit()
        elif retried:
            db.commit()
        return applied_total, None
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        try:
            update_sync_state(db, is_online=False, last_error=str(exc)[:500])
            db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
        return 0, str(exc)


def pull_bootstrap(db: ORMSession, *, force: bool = False) -> tuple[int, str | None]:
    """يجلب الشقق/الأسعار/الأصناف (ومجموعة المرجع) من السحابة.

    force=True يتجاهل علامة desktop_bootstrap_done — مفيد لمواءمة الأسعار بعد تعديل أونلاين.
    """
    settings = get_settings()
    if not force and not settings.desktop_bootstrap:
        return 0, None
    from modules.settings.service import get_setting, set_setting

    if (
        not force
        and (get_setting(db, "desktop_bootstrap_done", "0") or "0").strip() == "1"
    ):
        return 0, None
    base = _base_url()
    if not base or not settings.online_sync_api_key:
        return 0, "sync not configured"
    try:
        resp = _http_post(f"{base}/api/sync/bootstrap", {}, settings.online_sync_api_key)
        tables = (resp or {}).get("tables") or {}
        from modules.sync.bootstrap import apply_reference_snapshot

        count = apply_reference_snapshot(db, tables)
        set_setting(db, "desktop_bootstrap_done", "1")
        db.commit()
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        return 0, str(exc)

    try:
        db.expire_all()
        update_sync_state(db, is_online=True, last_error=None)
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
    return count, None


def pull_reference_refresh(db: ORMSession) -> tuple[int, str | None]:
    """تحديث قسري للشقق وأنواعها والأصناف من السحابة (أسعار الشقق وغيرها)."""
    return pull_bootstrap(db, force=True)
