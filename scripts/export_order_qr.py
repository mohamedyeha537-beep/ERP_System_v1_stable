"""Seed tables to 20, ensure QR tokens, write ZIP + HTML sheet to Desktop."""
from __future__ import annotations

import io
import secrets
import zipfile
from pathlib import Path

from sqlalchemy import text

from infra.db import get_engine
from modules.order_qr.schema_ensure import ensure_order_qr_schema
from modules.order_qr.qr_png import qr_data_uri, qr_png_bytes


def _token() -> str:
    return secrets.token_urlsafe(18)[:24]


def main() -> None:
    engine = get_engine()
    ensure_order_qr_schema(engine)

    with engine.begin() as conn:
        # Seed dining tables 1..20 if missing
        existing = {
            str(r[0]).strip()
            for r in conn.execute(text("SELECT name_ar FROM dining_tables")).all()
        }
        added = 0
        for i in range(1, 21):
            label = str(i)
            if label in existing:
                continue
            conn.execute(
                text(
                    "INSERT INTO dining_tables (name_ar, capacity, sort_order, is_active, qr_token) "
                    "VALUES (:n, 4, :s, 1, :t)"
                ),
                {"n": label, "s": i, "t": _token()},
            )
            existing.add(label)
            added += 1

        # Fill missing qr_token
        for table, col in (("dining_tables", "id"), ("hotel_rooms", "id")):
            rows = conn.execute(
                text(
                    f"SELECT {col} FROM {table} "
                    f"WHERE qr_token IS NULL OR qr_token = ''"
                )
            ).all()
            for (rid,) in rows:
                conn.execute(
                    text(f"UPDATE {table} SET qr_token = :t WHERE {col} = :id"),
                    {"t": _token(), "id": int(rid)},
                )

        base_row = conn.execute(
            text(
                "SELECT value FROM app_settings WHERE `key` = 'public_base_url' LIMIT 1"
            )
        ).first()
        # settings table may use different schema
        if base_row is None:
            try:
                base_row = conn.execute(
                    text(
                        "SELECT setting_value FROM app_settings "
                        "WHERE setting_key = 'public_base_url' LIMIT 1"
                    )
                ).first()
            except Exception:
                base_row = None
        import os

        base = (base_row[0] if base_row else "") or ""
        base = str(base).strip().rstrip("/")
        if not base or base.startswith("http://127.") or "192.168." in base:
            base = (os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
        if not base or base.startswith("http://127.") or "192.168." in base:
            base = (os.environ.get("ONLINE_SYNC_URL") or "").strip().rstrip("/")
        if not base or "192.168." in base or "127.0.0.1" in base:
            raise SystemExit(
                "Refuse offline QR: set public_base_url / PUBLIC_BASE_URL "
                "to an online HTTPS host (e.g. https://baytak.baytak.ly)."
            )

        tables = conn.execute(
            text(
                "SELECT id, name_ar, is_active, qr_token FROM dining_tables "
                "ORDER BY sort_order, id"
            )
        ).mappings().all()
        rooms = conn.execute(
            text(
                "SELECT id, number, is_active, qr_token FROM hotel_rooms "
                "ORDER BY number"
            )
        ).mappings().all()

    out_dir = Path(r"c:\Users\PIXEL\OneDrive\Desktop")
    zip_path = out_dir / "order_qr_codes.zip"
    html_path = out_dir / "order_qr_sheet.html"

    buf = io.BytesIO()
    cards: list[str] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for t in tables:
            tok = str(t["qr_token"])
            url = f"{base}/order/t/{tok}"
            safe = str(t["name_ar"]).replace(" ", "_")
            zf.writestr(f"tables/table_{safe}.png", qr_png_bytes(url, scale=8))
            zf.writestr(f"tables/table_{safe}.txt", url + "\n")
            cards.append(
                f'<div class="c"><img src="{qr_data_uri(url)}"/><b>طاولة {t["name_ar"]}</b>'
                f'<div class="u">{url}</div></div>'
            )
        for r in rooms:
            tok = str(r["qr_token"])
            url = f"{base}/order/r/{tok}"
            safe = str(r["number"]).replace(" ", "_")
            zf.writestr(f"rooms/room_{safe}.png", qr_png_bytes(url, scale=8))
            zf.writestr(f"rooms/room_{safe}.txt", url + "\n")
            cards.append(
                f'<div class="c"><img src="{qr_data_uri(url)}"/><b>شقة {r["number"]}</b>'
                f'<div class="u">{url}</div></div>'
            )
        zf.writestr(
            "README.txt",
            (
                f"base={base}\n"
                f"tables={len(tables)} rooms={len(rooms)}\n"
                "table: /order/t/{{token}}\n"
                "room: /order/r/{{token}}\n"
                "delivery: /shop\n"
            ),
        )

    zip_path.write_bytes(buf.getvalue())
    html_path.write_text(
        "<!DOCTYPE html><html lang=ar dir=rtl><meta charset=utf-8>"
        "<title>QR طاولات وشقق</title>"
        "<style>body{font-family:Tahoma,sans-serif;padding:1rem}"
        ".g{display:grid;grid-template-columns:repeat(auto-fill,minmax(10rem,1fr));gap:1rem}"
        ".c{border:1px solid #ddd;border-radius:10px;padding:.7rem;text-align:center}"
        ".c img{width:8.5rem;height:8.5rem}.u{font-size:10px;word-break:break-all;direction:ltr}"
        "@media print{.noprint{display:none}}</style>"
        f"<h1>بطاقات QR</h1><p class=noprint>الأساس: {base} · طاولات {len(tables)} · شقق {len(rooms)}</p>"
        f'<div class="g">{"".join(cards)}</div></html>',
        encoding="utf-8",
    )
    print("tables_added", added)
    print("tables", len(tables), "rooms", len(rooms))
    print("ZIP", zip_path)
    print("HTML", html_path)


if __name__ == "__main__":
    main()
