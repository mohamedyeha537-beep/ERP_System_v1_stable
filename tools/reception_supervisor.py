"""Windows logon task: keep one reception POS on its published port."""
import logging
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

PORT = 8011
RETRY_SECONDS = 10
log = logging.getLogger("pos.reception")


@contextmanager
def single_owner(path):
    import msvcrt

    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno != 13:  # EACCES: region already locked
                raise
            yield False
            return
        try:
            yield True
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _listening(port):
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def serve_once(root, port):
    if _listening(port):
        return None  # Manual server or another owner: never interrupt it.
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    env.update(
        POS_HOST="0.0.0.0", POS_RELOAD="0", PYTHONUNBUFFERED="1",
        PYTHONIOENCODING="utf-8",
        PATH=os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                             if "zkbiotime" not in p.lower()),
    )
    log.info("Starting reception POS on port %d", port)
    return subprocess.run(
        [sys.executable, "-X", "utf8", "run.py", str(port)], cwd=root, env=env,
        check=False,
    ).returncode


def supervise(root, port, *, wait=time.sleep):
    while True:
        try:
            result = serve_once(root, port)
            if result is not None:
                log.warning("POS exited (code %s); retry in %ss", result, RETRY_SECONDS)
        except OSError:
            log.exception("POS launch failed; retry in %ss", RETRY_SECONDS)
        wait(RETRY_SECONDS)


def main():
    state = Path(os.environ["LOCALAPPDATA"]) / "POS2"
    state.mkdir(exist_ok=True)
    with single_owner(state / "reception.lock") as owner:
        if owner:
            logging.basicConfig(
                level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                handlers=[RotatingFileHandler(state / "reception.log", maxBytes=256_000,
                                              backupCount=2, encoding="utf-8")],
            )
            log.info("Supervising reception port %d", PORT)
            supervise(Path(__file__).resolve().parents[1], PORT)


if __name__ == "__main__":
    main()
