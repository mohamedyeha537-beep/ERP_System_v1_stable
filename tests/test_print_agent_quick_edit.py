"""Ensure Windows Quick Edit disable helper is safe and callable."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_print_agent():
    path = Path(__file__).resolve().parents[1] / "tools" / "print_agent" / "print_agent.py"
    spec = importlib.util.spec_from_file_location("print_agent_mod", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_disable_windows_quick_edit_does_not_raise():
    mod = _load_print_agent()
    mod._disable_windows_quick_edit()


def test_disable_windows_quick_edit_swallows_errors(monkeypatch):
    mod = _load_print_agent()

    def boom():
        raise RuntimeError("no console")

    monkeypatch.setattr(mod, "sys", type("S", (), {"platform": "win32"})())
    import ctypes

    class BadKernel:
        def GetStdHandle(self, *_a, **_k):
            raise OSError("fail")

    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": BadKernel()})())
    mod._disable_windows_quick_edit()
