import os
import sys

# ZKBioTime وأدوات أخرى قد تضبط PYTHONHOME/PYTHONPATH عالمياً ويكسر Python 3.13
os.environ.pop("PYTHONHOME", None)
os.environ.pop("PYTHONPATH", None)

import socket

import uvicorn

# على Windows: منع مشاركة المنفذ عند فحص التوفر
_WIN_EXCLUSIVE = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)


def _resolve_port() -> int:
    """يشغّل التطبيق على 8011 افتراضياً مع إمكانية تمرير بورت آخر."""
    raw = os.getenv("POS_PORT") or os.getenv("PORT") or "8011"
    if len(sys.argv) > 1:
        raw = sys.argv[1]
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return 8011


def _port_is_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sys.platform == "win32" and _WIN_EXCLUSIVE is not None:
            sock.setsockopt(socket.SOL_SOCKET, _WIN_EXCLUSIVE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _pick_port(host: str, preferred: int) -> int:
    """Keep the advertised address stable and leave any existing listener alone."""
    if not _port_is_free(host, preferred):
        raise SystemExit(f"POS: cannot bind {host}:{preferred}; no second server started.")
    return preferred


def _reload_enabled() -> bool:
    default = "0" if sys.platform == "win32" else "1"
    return os.getenv("POS_RELOAD", default).strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _resolve_host() -> str:
    """0.0.0.0 = متاح من الهاتف على نفس الشبكة؛ 127.0.0.1 = هذا الجهاز فقط."""
    raw = (os.getenv("POS_HOST") or "0.0.0.0").strip()
    return raw or "0.0.0.0"


def _lan_ipv4s() -> list[str]:
    """عناوين LAN مفيدة لفتح النظام من الهاتف (بدون VMware/VPN/APIPA).

    لا يعتمد على الإنترنت: تعداد واجهات محلية أولاً، ثم UDP اختياري.
    """
    skip_prefixes = (
        "127.",
        "169.254.",
        "100.",  # Norton/Tailscale-like
        "192.168.56.",  # VirtualBox/VMware host-only
        "192.168.150.",
        "192.168.248.",
    )
    found: list[str] = []

    def _accept(ip: str) -> None:
        if not ip or any(ip.startswith(p) for p in skip_prefixes):
            return
        if ip not in found:
            found.append(ip)

    # 1) واجهات محلية — يعمل بدون بوابة/إنترنت
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            _accept(info[4][0])
    except OSError:
        pass
    # 2) UDP إلى عنوان عام: يفضّل واجهة المسار الافتراضي إن وُجدت (لا يرسل بيانات)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.3)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not any(ip.startswith(p) for p in skip_prefixes):
                if ip in found:
                    found.remove(ip)
                found.insert(0, ip)
            elif ip:
                _accept(ip)
    except OSError:
        pass
    return found


if __name__ == "__main__":
    host = _resolve_host()
    preferred = _resolve_port()
    port = _pick_port(host, preferred)
    use_reload = _reload_enabled()
    kwargs: dict = {"host": host, "port": port}
    if use_reload:
        kwargs["reload"] = True
        kwargs["reload_excludes"] = [
            "tools/*",
            "*.pyc",
            "__pycache__/*",
            "pos.db",
            "pos.db-*",
            "pos.zip",
            ".git/*",
            "agent-transcripts/*",
        ]
        kwargs["reload_delay"] = 0.5
    print(f"POS: http://127.0.0.1:{port}/")
    if host in ("0.0.0.0", "::"):
        for ip in _lan_ipv4s():
            print(f"هاتف/شبكة: http://{ip}:{port}/admin/kds")
    else:
        print(f"POS bind: http://{host}:{port}/")

    import logging

    class _QuietPrintAgentPoll(logging.Filter):
        """إخفاء طلبات heartbeat/jobs المتكررة من وكيل الطباعة."""

        def filter(self, record: logging.LogRecord) -> bool:
            msg = record.getMessage()
            if "/api/print-agent/heartbeat" in msg:
                return False
            if "GET /api/print-agent/jobs" in msg and " 200 " in msg:
                return False
            return True

    logging.getLogger("uvicorn.access").addFilter(_QuietPrintAgentPoll())

    uvicorn.run("app.main:app", **kwargs)
