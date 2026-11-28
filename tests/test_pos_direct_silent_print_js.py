"""POS print uses direct silent-print API (no iframe hang)."""
from pathlib import Path


def test_pos_receipt_print_posts_silent_print_directly():
    js = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "static"
        / "pos_receipt_print.js"
    ).read_text(encoding="utf-8")
    assert "silent-print" in js
    assert "جاري تجهيز الطباعة" in js
    assert "/pos/prebill/" in js
    assert "/pos/receipt/" in js
    block = js.split("global.posReceiptPrint")[1].split("global.posReceiptPreview")[0]
    assert "fetch(" in block
    assert "silentPrintUrl" in block
    assert "X-CSRF-Token" in js
    assert "printViaIframe" not in block
