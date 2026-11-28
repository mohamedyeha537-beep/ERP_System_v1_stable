"""Arabic receipt text should rasterize to ESC/POS image bytes."""
from __future__ import annotations

import json
import importlib.util
from pathlib import Path


def _load(name: str, rel: str):
    path = Path(__file__).resolve().parents[1] / "tools" / "print_agent" / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_text_has_arabic():
    raster = _load("escpos_raster_mod", "escpos_raster.py")
    assert raster.text_has_arabic("مطعم روف")
    assert not raster.text_has_arabic("Total 90.000")


def test_build_text_raster_block_produces_escpos():
    raster = _load("escpos_raster_mod2", "escpos_raster.py")
    raw = raster.build_text_raster_block(
        "مطعم وكافي روف\nأمر تجهيز\n1 x 90.000 = 90.000",
        80,
        font_size=20,
    )
    assert isinstance(raw, (bytes, bytearray))
    assert raw.startswith(b"\x1b\x40")
    assert b"\x1d\x76\x30" in raw or b"\x1dv0" in raw or len(raw) > 200


def test_build_text_raster_block_center_align():
    raster = _load("escpos_raster_mod_center", "escpos_raster.py")
    raw = raster.build_text_raster_block(
        "طلب مطبخ — معجنات\nبيتزا بيبيروني  x1",
        80,
        font_size=32,
        align="center",
    )
    assert isinstance(raw, (bytes, bytearray))
    assert len(raw) > 200


def test_prefer_text_raster_default_on_for_arabic():
    agent = _load("print_agent_mod", "print_agent.py")
    cfg = {"print_text_as_raster": True, "printers": {}}
    job = {"payload": "{}"}
    assert agent._prefer_text_raster(cfg, job, "فاتورة") is True
    assert agent._prefer_text_raster(cfg, job, "OK 123") is False


def test_resolve_raster_font_size_from_config():
    agent = _load("print_agent_mod_font", "print_agent.py")
    job = {"payload": "{}"}
    assert agent._resolve_raster_font_size({}, job) == 24
    assert agent._resolve_raster_font_size({"raster_font_size": 16}, job) == 16
    assert agent._resolve_raster_font_size({"raster_font_size": 99}, job) == 48
    assert (
        agent._resolve_raster_font_size(
            {
                "raster_font_size": 28,
                "printers": {"drinks": {"raster_font_size": 18}},
            },
            {"payload": json.dumps({"printer": {"local_printer_key": "drinks"}})},
        )
        == 18
    )
    assert (
        agent._resolve_raster_font_size(
            {"kitchen_font_size": 22, "receipt_font_size": 26, "raster_font_size": 24},
            {"job_type": "kitchen_ticket", "payload": "{}"},
        )
        == 22
    )
    assert (
        agent._resolve_raster_font_size(
            {"kitchen_font_size": 22, "receipt_font_size": 26, "raster_font_size": 24},
            {"job_type": "receipt", "payload": "{}"},
        )
        == 26
    )
