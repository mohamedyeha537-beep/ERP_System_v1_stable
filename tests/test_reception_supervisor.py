import os
from pathlib import Path
import socket
import subprocess

import pytest

from tools import reception_supervisor as supervisor


def test_does_not_launch_or_stop_an_existing_listener(monkeypatch, tmp_path):
    with socket.socket() as owner:
        owner.bind(("127.0.0.1", 0))
        owner.listen()
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("duplicate launch"))
        assert supervisor.serve_once(tmp_path, owner.getsockname()[1]) is None


def test_relaunches_after_child_exits_without_inheriting_bad_python_path(tmp_path, monkeypatch):
    # Real child, no POS database or server. Two successive runs use the same fixed port.
    (tmp_path / "run.py").write_text(
        "import os,sys\nfrom pathlib import Path\n"
        "assert 'zkbiotime' not in os.environ['PATH'].lower()\n"
        "assert not os.getenv('PYTHONPATH') and not os.getenv('PYTHONHOME')\n"
        "assert os.environ['POS_RELOAD']=='0'\n"
        "with Path('started').open('a') as f: f.write(sys.argv[1]+'\\n')\n"
        "sys.exit(7)\n", encoding="utf-8"
    )
    monkeypatch.setenv("PATH", os.environ["PATH"] + os.pathsep + r"C:\ZKBioTime\example")
    monkeypatch.setenv("PYTHONPATH", r"C:\ZKBioTime")
    monkeypatch.setenv("PYTHONHOME", "invalid")
    monkeypatch.setattr(supervisor, "_listening", lambda port: False)
    class EndTest(Exception):
        pass
    waits = []
    def wait(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise EndTest
    with pytest.raises(EndTest):
        supervisor.supervise(tmp_path, 8011, wait=wait)
    assert (tmp_path / "started").read_text().splitlines() == ["8011", "8011"]
    assert all(seconds >= 1 for seconds in waits)


@pytest.mark.skipif(os.name != "nt", reason="Windows logon task lock")
def test_only_one_supervisor_can_own_the_job(tmp_path):
    with supervisor.single_owner(tmp_path / "lock") as first:
        with supervisor.single_owner(tmp_path / "lock") as second:
            assert first and not second
    with supervisor.single_owner(tmp_path / "lock") as replacement:
        assert replacement
