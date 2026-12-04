"""ZKBioTime connection: a local install uses attsite.ini, not a stale remote host."""
from __future__ import annotations

from modules.hr.zkbio_config import ZkBioDbConfig, get_zkbio_db_config


def test_local_install_uses_ini_not_stale_remote_host(monkeypatch):
    ini = ZkBioDbConfig(
        host="127.0.0.1",
        port=7496,
        dbname="biotime",
        user="postgres",
        password="from-ini",
    )
    settings = {
        "zk_biotime_host": "192.168.10.80",
        "zk_biotime_port": "7406",
        "zk_biotime_db": "other",
        "zk_biotime_user": "other",
        "zk_biotime_password": "from-settings",
    }
    monkeypatch.setattr(
        "modules.hr.zkbio_config.read_attsite_ini", lambda path=None: ini
    )
    monkeypatch.setattr(
        "modules.hr.zkbio_config.get_setting",
        lambda db, key, default="": settings.get(key, default),
    )
    monkeypatch.setattr(
        "modules.hr.zkbio_config.get_int",
        lambda db, key, default=0: int(settings.get(key, default)),
    )

    cfg = get_zkbio_db_config(None)

    assert cfg is not None
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 7496
    assert cfg.dbname == "biotime"
    assert cfg.user == "postgres"
    assert cfg.password == "from-ini"


def test_remote_settings_used_when_zkbiotime_is_not_installed(monkeypatch):
    settings = {
        "zk_biotime_host": "192.168.10.50",
        "zk_biotime_port": "7496",
        "zk_biotime_db": "biotime",
        "zk_biotime_user": "postgres",
        "zk_biotime_password": "from-settings",
    }
    monkeypatch.setattr(
        "modules.hr.zkbio_config.read_attsite_ini", lambda path=None: None
    )
    monkeypatch.setattr(
        "modules.hr.zkbio_config.get_setting",
        lambda db, key, default="": settings.get(key, default),
    )
    monkeypatch.setattr(
        "modules.hr.zkbio_config.get_int",
        lambda db, key, default=0: int(settings.get(key, default)),
    )

    cfg = get_zkbio_db_config(None)

    assert cfg is not None
    assert cfg.host == "192.168.10.50"
    assert cfg.port == 7496
    assert cfg.password == "from-settings"
