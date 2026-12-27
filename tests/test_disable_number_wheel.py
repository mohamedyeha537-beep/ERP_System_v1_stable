"""منع عجلة الفأرة من تغيير قيم حقول type=number."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "app" / "static" / "disable_number_wheel.js"


def test_disable_number_wheel_script_exists_and_blocks_focused_number_inputs():
    assert SCRIPT.is_file()
    src = SCRIPT.read_text(encoding="utf-8")
    assert "type === \"number\"" in src or "type === 'number'" in src
    assert "preventDefault" in src
    assert "wheel" in src
    assert "passive: false" in src or "passive:false" in src


def test_base_layouts_include_disable_number_wheel_script():
    for name in ("base.html", "base_pos.html"):
        html = (ROOT / "app" / "templates" / name).read_text(encoding="utf-8")
        assert "disable_number_wheel.js" in html, name
