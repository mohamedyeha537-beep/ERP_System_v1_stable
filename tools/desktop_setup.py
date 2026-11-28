"""معالج إعداد نسخة الديسكتوب وربطها بالسيرفر الذي يختاره المستخدم.

من مجلد المشروع:
  .venv\\Scripts\\python.exe tools\\desktop_setup.py --server https://pos.baytak.ly --site reception-1 --key المفتاح --password كلمة-محلية
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.sync.desktop_config import (  # noqa: E402
    new_api_key,
    render_desktop_env,
    validate_api_key,
    validate_server_url,
    validate_site_id,
)


def _ask(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def main() -> int:
    parser = argparse.ArgumentParser(description="إعداد نسخة ديسكتوب مرتبطة بسيرفر")
    parser.add_argument("--server", default="")
    parser.add_argument("--site", default="")
    parser.add_argument("--key", default="")
    parser.add_argument("--password", default="")
    args = parser.parse_args()

    server = args.server or _ask("عنوان السيرفر", "https://pos.baytak.ly")
    site = args.site or _ask("اسم هذا الجهاز بالإنجليزية", "reception-1")
    key = args.key
    generated = False
    if not key:
        typed = _ask("مفتاح الربط (اتركه فارغاً ليُنشأ مفتاح جديد)")
        if typed:
            key = typed
        else:
            key = new_api_key()
            generated = True
    password = args.password or _ask("كلمة دخول المدير على هذا الجهاز")

    try:
        server = validate_server_url(server)
        site = validate_site_id(site)
        key = validate_api_key(key)
        body = render_desktop_env(
            server_url=server,
            site_id=site,
            api_key=key,
            admin_password=password,
            secret_key=secrets.token_urlsafe(32),
        )
    except ValueError as exc:
        print(exc)
        return 1

    desktop = ROOT / "desktop"
    data = desktop / "data"
    data.mkdir(parents=True, exist_ok=True)
    (desktop / "desktop.env").write_text(body, encoding="utf-8")
    note = (
        "نسخة الديسكتوب\n"
        f"السيرفر: {server}\n"
        f"اسم الجهاز: {site}\n"
        "التشغيل: desktop\\start-desktop.ps1\n"
        "الدخول المحلي: admin وكلمة المرور التي كتبتها في الإعداد.\n"
        "عند أول اتصال تُجلب الشقق والأصناف والعملاء. أرصدة المحافظ لا تُنسخ.\n"
        "الحجوزات والمبيعات الجديدة على هذا الجهاز تُرفع عند عودة الإنترنت.\n"
        "ضع نفس مفتاح الربط على السيرفر في ONLINE_SYNC_API_KEY ثم أعد تشغيله.\n"
    )
    if generated:
        note += f"المفتاح الجديد:\n{key}\n"
    (desktop / "اقرأني.txt").write_text(note, encoding="utf-8")
    print(note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
