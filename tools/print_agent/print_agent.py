#!/usr/bin/env python3
"""وكيل طباعة محلي — يسحب print_jobs من السيرفر ويطبع ESC/POS على الشبكة.

مصمم للعمل كخدمة Windows (NSSM) مع:
- مهلة على الطباعة حتى لا يتجمد الـ spooler
- تدوير السجلات
- الخروج عند فشل متكرر ليُعاد تشغيله تلقائياً
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import socket
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path

LOG = logging.getLogger("print_agent")
AGENT_VERSION = "1.3"

# مهلة الطباعة (ث) — إن تجاوزتها المهمة تُعلَّم فاشلة ويستمر الاستعلام
DEFAULT_PRINT_TIMEOUT = 45
# بعد هذا العدد من أخطاء الاستعلام المتتالية يخرج الوكيل (NSSM يعيد التشغيل)
DEFAULT_MAX_POLL_FAILURES = 30


def _disable_windows_quick_edit() -> None:
    """يمنع تجمّد CMD عند النقر (وضع Select / Quick Edit)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        ENABLE_QUICK_EDIT = 0x0040
        ENABLE_EXTENDED_FLAGS = 0x0080
        new_mode = (mode.value | ENABLE_EXTENDED_FLAGS) & ~ENABLE_QUICK_EDIT
        kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass


def load_config(path: Path) -> dict:
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def _normalize_base_url(url: str) -> str:
    return (url or "").strip().rstrip("/")


def resolve_servers(cfg: dict) -> list[dict]:
    """يبني قائمة السيرفرات من servers أو server_urls أو server_url القديم.

    الشكل المفضّل:
      "servers": [
        {"url": "http://127.0.0.1:8011/", "agent_token": "..."},
        {"url": "https://baytak.baytak.ly/", "agent_token": "..."}
      ]
    """
    raw_servers = cfg.get("servers")
    if isinstance(raw_servers, list) and raw_servers:
        out: list[dict] = []
        default_token = (cfg.get("agent_token") or "").strip()
        for item in raw_servers:
            if isinstance(item, str):
                url = _normalize_base_url(item)
                token = default_token
            elif isinstance(item, dict):
                url = _normalize_base_url(str(item.get("url") or ""))
                token = (item.get("agent_token") or default_token or "").strip()
            else:
                continue
            if not url or not token:
                continue
            out.append({"url": url, "agent_token": token})
        if out:
            return out

    raw_urls = cfg.get("server_urls")
    if isinstance(raw_urls, list) and raw_urls:
        token = (cfg.get("agent_token") or "").strip()
        token_map = cfg.get("agent_tokens") if isinstance(cfg.get("agent_tokens"), dict) else {}
        out = []
        for item in raw_urls:
            url = _normalize_base_url(str(item or ""))
            if not url:
                continue
            per = (token_map.get(url) or token_map.get(url + "/") or token or "").strip()
            if not per:
                continue
            out.append({"url": url, "agent_token": per})
        if out:
            return out

    url = _normalize_base_url(str(cfg.get("server_url") or ""))
    token = (cfg.get("agent_token") or "").strip()
    if url and token:
        return [{"url": url, "agent_token": token}]
    return []


def apply_server(cfg: dict, server: dict) -> dict:
    """نسخة من الإعدادات مع server_url و agent_token للسيرفر النشط (بدون تعديل الأصل)."""
    return {
        **cfg,
        "server_url": _normalize_base_url(str(server.get("url") or "")),
        "agent_token": (server.get("agent_token") or "").strip(),
    }


def api_request(
    cfg: dict,
    method: str,
    path: str,
    body: dict | None = None,
    *,
    timeout: float = 15,
) -> dict:
    url = cfg["server_url"].rstrip("/") + path
    data = None
    # Cloudflare Error 1010 يحظر Python-urllib الافتراضي — نستخدم ترويسة متصفح.
    ua = (
        (cfg.get("user_agent") or "").strip()
        or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36 POS-PrintAgent/1.0"
        )
    )
    headers = {
        "X-Agent-Token": cfg["agent_token"],
        "Accept": "application/json",
        "User-Agent": ua,
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _fetch_server_jobs(
    cfg: dict,
    server: dict,
    *,
    do_heartbeat: bool,
    timeout: float = 5,
) -> dict:
    """يجلب المهام من سيرفر واحد (يُستدعى بالتوازي مع السيرفرات الأخرى)."""
    active = apply_server(cfg, server)
    label = active["server_url"]
    if do_heartbeat:
        try:
            api_request(
                active,
                "POST",
                "/api/print-agent/heartbeat",
                {
                    "hostname": socket.gethostname(),
                    "version": AGENT_VERSION,
                },
                timeout=timeout,
            )
            LOG.info("متصل [%s] — بانتظار مهام طباعة", label)
        except Exception as hb_exc:
            LOG.warning("heartbeat failed [%s]: %s", label, hb_exc)
    data = api_request(active, "GET", "/api/print-agent/jobs", timeout=timeout)
    return {
        "ok": True,
        "active": active,
        "label": label,
        "jobs": list(data.get("jobs") or []),
        "auth_fail": False,
        "error": None,
    }


def poll_all_servers(
    cfg: dict,
    servers: list[dict],
    *,
    print_timeout: float,
    do_heartbeat: bool,
) -> dict:
    """يستعلم كل السيرفرات بالتوازي (محلي + أونلاين) ثم يطبع المهام بالتسلسل."""
    ok_count = 0
    fail_count = 0
    auth_fail_count = 0
    jobs_seen = 0
    poll_timeout = float(cfg.get("server_poll_timeout_seconds", 5))
    fetched: list[dict] = []

    def _one(server: dict) -> dict:
        try:
            return _fetch_server_jobs(
                cfg,
                server,
                do_heartbeat=do_heartbeat,
                timeout=poll_timeout,
            )
        except urllib.error.HTTPError as exc:
            label = _normalize_base_url(str(server.get("url") or ""))
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            LOG.warning("HTTP %s [%s]: %s", exc.code, label, body)
            return {
                "ok": False,
                "active": apply_server(cfg, server),
                "label": label,
                "jobs": [],
                "auth_fail": exc.code == 401,
                "error": exc,
            }
        except Exception as exc:
            label = _normalize_base_url(str(server.get("url") or ""))
            LOG.warning("poll error [%s]: %s", label, exc)
            return {
                "ok": False,
                "active": apply_server(cfg, server),
                "label": label,
                "jobs": [],
                "auth_fail": False,
                "error": exc,
            }

    workers = max(1, len(servers))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(_one, servers):
            fetched.append(result)

    for result in fetched:
        label = result["label"]
        if not result["ok"]:
            fail_count += 1
            if result.get("auth_fail"):
                auth_fail_count += 1
                LOG.error(
                    "رمز الوكيل غير صالح على %s — راجع /admin/printing/agents",
                    label,
                )
            continue
        ok_count += 1
        active = result["active"]
        for job in result["jobs"]:
            jobs_seen += 1
            try:
                process_job(active, job, print_timeout=print_timeout)
            except Exception as exc:
                LOG.exception("job %s failed [%s]: %s", job.get("id"), label, exc)
                try:
                    api_request(
                        active,
                        "POST",
                        f"/api/print-agent/jobs/{job['id']}/failed",
                        {"error_message": str(exc)[:500]},
                        timeout=poll_timeout,
                    )
                except Exception:
                    LOG.exception("could not report failure [%s]", label)

    return {
        "ok_count": ok_count,
        "fail_count": fail_count,
        "auth_fail_count": auth_fail_count,
        "jobs_seen": jobs_seen,
        "server_count": len(servers),
    }


def resolve_printer_target(cfg: dict, job: dict) -> tuple[str, int | str, int]:
    """يُرجع (mode, target, port) — mode: tcp أو windows."""
    payload_raw = job.get("payload") or ""
    host, port = None, 9100
    windows_name: str | None = None
    try:
        payload = json.loads(payload_raw)
        meta = payload.get("printer") or {}
        key = meta.get("local_printer_key") or job.get("local_printer_key")
        printer_cfg = cfg.get("printers", {}).get(key, {}) if key else {}
        windows_name = (
            printer_cfg.get("windows_name")
            or printer_cfg.get("name")
            or cfg.get("fallback_windows_name")
            or ""
        ).strip() or None
        prefer_windows = bool(
            printer_cfg.get("prefer_windows_name") or cfg.get("prefer_windows_name")
        )
        if prefer_windows and windows_name:
            return "windows", windows_name, 0
        if meta.get("ip_address"):
            host = meta["ip_address"]
            port = int(meta.get("port") or 9100)
        elif key and key in cfg.get("printers", {}):
            p = cfg["printers"][key]
            host = p.get("host")
            port = int(p.get("port", 9100))
            windows_name = (p.get("windows_name") or p.get("name") or "").strip() or None
        elif key and sys.platform == "win32":
            windows_name = key.strip()
    except json.JSONDecodeError:
        pass
    if windows_name and not host:
        return "windows", windows_name, 0
    if not host:
        raise ValueError(
            "لا عنوان طابعة في المهمة أو config.json — "
            "أضف IP أو windows_name / اسم طابعة ويندوز في local_printer_key"
        )
    return "tcp", host, port


def parse_job_payload(job: dict) -> tuple[str, str | None, str | None, dict]:
    payload_raw = job.get("payload") or ""
    try:
        payload = json.loads(payload_raw)
        if isinstance(payload, dict):
            text = str(payload.get("text") or "")
            logo = (payload.get("logo_url") or "").strip() or None
            img = (payload.get("image_b64") or "").strip() or None
            if payload.get("print_mode") == "raster" and img:
                return "", None, img, payload
            return text, logo, None, payload
    except json.JSONDecodeError:
        pass
    return payload_raw, None, None, {}


def _sanitize_line_for_escpos(line: str) -> str:
    """رموز لا تدعمها معظم طابعات POS-80 الحرارية."""
    import re

    line = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", line)
    return (
        line.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2190", "<")
        .replace("\u2192", ">")
        .replace("\U0001f4de", "Tel:")
        .replace("📞", "Tel:")
        .replace("↳", ">")
        .replace("—", "-")
    )


def _resolve_profile(cfg: dict, job: dict) -> str:
    profile = str(cfg.get("escpos_profile") or "cp1256_22").strip().lower()
    try:
        payload = json.loads(job.get("payload") or "{}")
        key = (payload.get("printer") or {}).get("local_printer_key") or job.get(
            "local_printer_key"
        )
        if key and key in cfg.get("printers", {}):
            p = cfg["printers"][key]
            if p.get("profile"):
                profile = str(p["profile"]).strip().lower()
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    return profile


def _printer_cfg_for_job(cfg: dict, job: dict) -> dict:
    try:
        payload = json.loads(job.get("payload") or "{}")
        key = (payload.get("printer") or {}).get("local_printer_key") or job.get(
            "local_printer_key"
        )
        if key and key in cfg.get("printers", {}):
            return cfg["printers"][key] or {}
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    return {}


def _resolve_raster_threshold(cfg: dict, job: dict) -> int:
    val = _printer_cfg_for_job(cfg, job).get("raster_threshold")
    if val is None:
        val = cfg.get("raster_threshold", 160)
    try:
        return max(1, min(254, int(val)))
    except (TypeError, ValueError):
        return 160


def _resolve_raster_font_size(cfg: dict, job: dict) -> int:
    """حجم خط صورة الطباعة (نص→raster) — متوسط موحّد للفاتورة وأوامر التجهيز."""
    job_type = str(job.get("job_type") or "").strip().lower()
    pcfg = _printer_cfg_for_job(cfg, job)
    val = None
    if job_type in ("kitchen_ticket", "test"):
        val = pcfg.get("kitchen_font_size")
        if val is None:
            val = cfg.get("kitchen_font_size")
    elif job_type in ("receipt",):
        val = pcfg.get("receipt_font_size")
        if val is None:
            val = cfg.get("receipt_font_size")
    if val is None:
        val = pcfg.get("raster_font_size")
    if val is None:
        val = cfg.get("raster_font_size", 24)
    try:
        return max(12, min(48, int(val)))
    except (TypeError, ValueError):
        return 24


def _encode_lines(text: str, encoding: str) -> list[bytes]:
    lines_out: list[bytes] = []
    for line in text.splitlines():
        clean = _sanitize_line_for_escpos(line)
        try:
            lines_out.append(clean.encode(encoding, errors="strict"))
        except (LookupError, UnicodeEncodeError):
            lines_out.append(clean.encode("cp1256", errors="replace"))
    return lines_out


def escpos_encode(text: str, cfg: dict, job: dict) -> bytes:
    profile = _resolve_profile(cfg, job)
    out = bytearray(b"\x1b\x40")
    out.extend(b"\x1b\x21\x00")

    if profile == "utf8":
        out.extend(b"\x1c\x26")
        out.extend(b"\x1c\x43\xff")
        out.extend(b"\x1b\x61\x02")
        for chunk in _encode_lines(text, "utf-8"):
            out.extend(chunk + b"\n")
    elif profile == "cp720_21":
        out.extend(bytes([0x1B, 0x74, 21]))
        out.extend(b"\x1b\x61\x02")
        for chunk in _encode_lines(text, "cp720"):
            out.extend(chunk + b"\n")
    elif profile == "cp1256_22":
        out.extend(bytes([0x1B, 0x74, 22]))
        out.extend(b"\x1b\x61\x02")
        for chunk in _encode_lines(text, "cp1256"):
            out.extend(chunk + b"\n")
    else:
        enc = str(cfg.get("escpos_encoding") or "cp1256").strip()
        try:
            table = int(cfg.get("escpos_code_table", 22))
        except (TypeError, ValueError):
            table = 22
        out.extend(bytes([0x1B, 0x74, table & 0xFF]))
        out.extend(b"\x1b\x61\x02")
        for chunk in _encode_lines(text, enc):
            out.extend(chunk + b"\n")

    out.extend(b"\n\n\x1dV\x00")
    return bytes(out)


def send_raw_tcp(host: str, port: int, data: bytes) -> None:
    with socket.create_connection((host, port), timeout=8) as sock:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        sock.sendall(data)


def send_raw_windows(printer_name: str, data: bytes) -> None:
    try:
        import win32print  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError(
            "لطباعة على طابعة ويندوز ثبّت: pip install pywin32"
        ) from exc
    requested_name = (printer_name or "").strip()
    if not requested_name or requested_name == "__DEFAULT__":
        requested_name = win32print.GetDefaultPrinter()
    # لا نُحوِّل لطابعة ويندوز الافتراضية عند فشل الاسم —
    # ذلك كان يطبع تذكرة المشويات على طابعة المشروبات بصمت.
    try:
        h = win32print.OpenPrinter(requested_name)
    except Exception as exc:
        raise RuntimeError(
            f"تعذّر فتح طابعة ويندوز {requested_name!r} — "
            "تحقق من الاسم في config.json وقائمة Printers & scanners"
        ) from exc
    try:
        win32print.StartDocPrinter(h, 1, ("POS Receipt", None, "RAW"))
        try:
            win32print.StartPagePrinter(h)
            win32print.WritePrinter(h, data)
            win32print.EndPagePrinter(h)
        finally:
            win32print.EndDocPrinter(h)
    finally:
        win32print.ClosePrinter(h)


def _prefer_text_raster(cfg: dict, job: dict, text: str) -> bool:
    """Xprinter وغيرها تطبع العربية بشكل صحيح كصورة وليس كنص ESC/POS."""
    pcfg = _printer_cfg_for_job(cfg, job)
    flag = pcfg.get("print_text_as_raster")
    if flag is None:
        flag = cfg.get("print_text_as_raster", True)
    if not flag:
        return False
    # أي حرف عربي → صورة (حتى إن فشل استيراد وحدة الرسم)
    return any("\u0600" <= ch <= "\u06FF" for ch in (text or ""))


def _build_raw(cfg: dict, job: dict) -> tuple[bytes, str]:
    from escpos_raster import (
        build_logo_block,
        build_receipt_raster_block,
        build_text_raster_block,
    )

    text, logo_url, image_b64, payload = parse_job_payload(job)
    paper = 80
    try:
        paper = int((payload.get("printer") or {}).get("paper_width") or 80)
    except (TypeError, ValueError, AttributeError):
        pass
    threshold = _resolve_raster_threshold(cfg, job)
    font_size = _resolve_raster_font_size(cfg, job)
    if image_b64:
        raw = build_receipt_raster_block(
            image_b64, paper, threshold=threshold
        )
        return raw, " (raster)"
    logo_block = build_logo_block(
        cfg, logo_url, paper, threshold=threshold
    )
    if _prefer_text_raster(cfg, job, text):
        try:
            job_type = str(job.get("job_type") or "").strip().lower()
            # أوامر التجهيز: خط أوضح وأسطر متوسطة على عرض الورق
            align = "center" if job_type in ("kitchen_ticket", "test") else "right"
            raw = logo_block + build_text_raster_block(
                text,
                paper,
                threshold=threshold,
                font_size=font_size,
                align=align,
            )
            return raw, " (text-raster)"
        except Exception as exc:
            LOG.warning("text raster failed — fallback ESC/POS: %s", exc)
    return logo_block + escpos_encode(text, cfg, job), ""


def _do_print(cfg: dict, job: dict, mode: str, target: str | int, port: int) -> str:
    raw, tag = _build_raw(cfg, job)
    if mode == "windows":
        send_raw_windows(str(target), raw)
        return f"Windows[{target}]{tag}"
    try:
        send_raw_tcp(str(target), int(port), raw)
        return f"{target}:{port}{tag}"
    except Exception as exc:
        fallback = (cfg.get("fallback_windows_name") or "").strip()
        if not fallback and cfg.get("prefer_windows_name"):
            fallback = "__DEFAULT__"
        if not fallback:
            raise
        LOG.warning(
            "TCP print failed for job %s (%s) — trying Windows fallback %r",
            job.get("id"),
            exc,
            fallback,
        )
        send_raw_windows(fallback, raw)
        return f"Windows[{fallback}]{tag}"


def process_job(cfg: dict, job: dict, *, print_timeout: float) -> None:
    jid = job["id"]
    try:
        api_request(cfg, "POST", f"/api/print-agent/jobs/{jid}/claim")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            LOG.info("job %s skipped — already claimed or finished", jid)
            return
        raise
    mode, target, port = resolve_printer_target(cfg, job)
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(_do_print, cfg, job, mode, target, port)
        try:
            dest = fut.result(timeout=print_timeout)
        except FuturesTimeout as exc:
            raise TimeoutError(
                f"انتهت مهلة الطباعة ({print_timeout:.0f}ث) — "
                "الطابعة أو spooler متوقف/معلّق"
            ) from exc
    LOG.info("printed job %s -> %s", jid, dest)
    try:
        api_request(cfg, "POST", f"/api/print-agent/jobs/{jid}/printed")
    except urllib.error.HTTPError as exc:
        # الطباعة المحلية نجحت؛ فشل التأكيد على السيرفر لا يعيد إرسال الورقة
        if exc.code in (404, 409):
            LOG.warning(
                "job %s printed locally but server confirm returned %s — skipping",
                jid,
                exc.code,
            )
            return
        raise


def _setup_logging(log_path: Path) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    fh = logging.handlers.RotatingFileHandler(
        log_path,
        maxBytes=2_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    root.handlers.clear()
    root.addHandler(sh)
    root.addHandler(fh)


def main() -> int:
    base = Path(__file__).resolve().parent
    _setup_logging(base / "print_agent.log")
    _disable_windows_quick_edit()
    cfg_path = base / "config.json"
    if not cfg_path.exists():
        LOG.error("أنشئ config.json من config.json.example")
        return 1
    cfg = load_config(cfg_path)
    servers = resolve_servers(cfg)
    if not servers:
        LOG.error(
            "لا يوجد server_url/servers صالح في config.json "
            "(يلزم url + agent_token)"
        )
        return 1
    poll_interval = float(cfg.get("poll_interval_seconds", 2))
    heartbeat_interval = float(cfg.get("heartbeat_interval_seconds", 30))
    print_timeout = float(cfg.get("print_timeout_seconds", DEFAULT_PRINT_TIMEOUT))
    max_poll_failures = int(cfg.get("max_poll_failures", DEFAULT_MAX_POLL_FAILURES))
    LOG.info(
        "وكيل الطباعة v%s — السيرفرات: %s (استعلام كل %.1fs، مهلة طباعة %.0fs)",
        AGENT_VERSION,
        ", ".join(s["url"] for s in servers),
        poll_interval,
        print_timeout,
    )
    LOG.info(
        "يعمل في الخلفية — لا تضغط داخل النافذة. إن ظهر Select اضغط Esc."
    )
    last_heartbeat = 0.0
    consecutive_poll_failures = 0
    while True:
        now = time.monotonic()
        do_heartbeat = now - last_heartbeat >= heartbeat_interval
        result = poll_all_servers(
            cfg,
            servers,
            print_timeout=print_timeout,
            do_heartbeat=do_heartbeat,
        )
        if do_heartbeat:
            last_heartbeat = now
        if result["ok_count"] > 0:
            consecutive_poll_failures = 0
        else:
            consecutive_poll_failures += 1
            LOG.warning(
                "كل السيرفرات فشلت (%s/%s)",
                consecutive_poll_failures,
                max_poll_failures,
            )
            # خروج فقط إذا فشلت المصادقة على كل السيرفرات وليس مجرد انقطاع شبكة
            if (
                result["auth_fail_count"] >= result["server_count"]
                and result["server_count"] > 0
            ):
                LOG.error("رمز الوكيل غير صالح على كل السيرفرات")
                return 2
        if consecutive_poll_failures >= max_poll_failures:
            LOG.error(
                "فشل الاستعلام %s مرات متتالية — الخروج لإعادة التشغيل التلقائي",
                consecutive_poll_failures,
            )
            return 3
        time.sleep(poll_interval)


if __name__ == "__main__":
    sys.exit(main())
