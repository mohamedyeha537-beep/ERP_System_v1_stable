import runpy
import socket
import sys
from pathlib import Path

import pytest

import run


@pytest.mark.parametrize("port", [8011, 8021])
def test_busy_configured_port_is_not_replaced_or_terminated(monkeypatch, port):
    monkeypatch.setattr(run, "_port_is_free", lambda *args: False)
    with pytest.raises(SystemExit):
        run._pick_port("127.0.0.1", port)


def test_occupied_port_rejects_duplicate_before_application_start(monkeypatch):
    import subprocess
    import uvicorn

    with socket.socket() as owner:
        owner.bind(("127.0.0.1", 0))
        owner.listen()
        port = owner.getsockname()[1]
        monkeypatch.setattr(sys, "argv", ["run.py", str(port)])
        monkeypatch.setenv("POS_HOST", "127.0.0.1")
        monkeypatch.delenv("POS_SKIP_STALE_KILL", raising=False)
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process management"))
        monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("started duplicate"))
        with pytest.raises(SystemExit):
            runpy.run_path(str(Path(run.__file__)), run_name="__main__")
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass


def test_launcher_uses_configured_free_port(monkeypatch):
    monkeypatch.setattr(run, "_port_is_free", lambda *args: True)
    assert run._pick_port("127.0.0.1", 8021) == 8021
