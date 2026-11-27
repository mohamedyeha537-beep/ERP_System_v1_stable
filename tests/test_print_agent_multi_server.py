"""Print agent should poll local and online servers from one config."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_print_agent():
    path = Path(__file__).resolve().parents[1] / "tools" / "print_agent" / "print_agent.py"
    spec = importlib.util.spec_from_file_location("print_agent_multi", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resolve_servers_from_servers_list():
    mod = _load_print_agent()
    cfg = {
        "servers": [
            {"url": "http://127.0.0.1:8011/", "agent_token": "local-tok"},
            {"url": "https://baytak.baytak.ly/", "agent_token": "online-tok"},
        ],
        "server_url": "https://ignored.example/",
        "agent_token": "ignored",
    }
    servers = mod.resolve_servers(cfg)
    assert len(servers) == 2
    assert servers[0]["url"] == "http://127.0.0.1:8011"
    assert servers[0]["agent_token"] == "local-tok"
    assert servers[1]["url"] == "https://baytak.baytak.ly"
    assert servers[1]["agent_token"] == "online-tok"


def test_resolve_servers_falls_back_to_legacy_server_url():
    mod = _load_print_agent()
    cfg = {
        "server_url": "https://baytak.baytak.ly/",
        "agent_token": "only-one",
    }
    servers = mod.resolve_servers(cfg)
    assert servers == [
        {"url": "https://baytak.baytak.ly", "agent_token": "only-one"}
    ]


def test_resolve_servers_from_server_urls_with_shared_token():
    mod = _load_print_agent()
    cfg = {
        "server_urls": [
            "http://127.0.0.1:8011/",
            "https://baytak.baytak.ly/",
        ],
        "agent_token": "shared",
    }
    servers = mod.resolve_servers(cfg)
    assert [s["url"] for s in servers] == [
        "http://127.0.0.1:8011",
        "https://baytak.baytak.ly",
    ]
    assert all(s["agent_token"] == "shared" for s in servers)


def test_apply_server_sets_active_url_and_token():
    mod = _load_print_agent()
    cfg = {"poll_interval_seconds": 2}
    out = mod.apply_server(
        cfg,
        {"url": "http://127.0.0.1:8011", "agent_token": "tok-a"},
    )
    assert out["server_url"] == "http://127.0.0.1:8011"
    assert out["agent_token"] == "tok-a"
    assert cfg.get("server_url") is None  # immutable: original untouched


def test_api_request_uses_active_server_url(monkeypatch):
    mod = _load_print_agent()
    captured = {}

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok":true}'

    def fake_urlopen(req, timeout=15):
        captured["url"] = req.full_url
        captured["token"] = req.headers.get("X-agent-token") or req.headers.get(
            "X-Agent-Token"
        )
        return FakeResp()

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    cfg = {
        "server_url": "http://127.0.0.1:8011",
        "agent_token": "abc",
        "user_agent": "test-ua",
    }
    data = mod.api_request(cfg, "GET", "/api/print-agent/jobs")
    assert data == {"ok": True}
    assert captured["url"] == "http://127.0.0.1:8011/api/print-agent/jobs"


def test_poll_all_servers_skips_unreachable_and_keeps_reachable(monkeypatch):
    mod = _load_print_agent()
    calls = []

    def fake_api(cfg, method, path, body=None, *, timeout=15):
        calls.append((cfg["server_url"], method, path))
        if "127.0.0.1" in cfg["server_url"]:
            raise ConnectionError("offline local down")
        if path.endswith("/jobs"):
            return {"jobs": [{"id": 9}]}
        return {"ok": True}

    processed = []

    def fake_process(cfg, job, *, print_timeout):
        processed.append((cfg["server_url"], job["id"]))

    monkeypatch.setattr(mod, "api_request", fake_api)
    monkeypatch.setattr(mod, "process_job", fake_process)

    servers = [
        {"url": "http://127.0.0.1:8011", "agent_token": "local"},
        {"url": "https://baytak.baytak.ly", "agent_token": "online"},
    ]
    base_cfg = {"poll_interval_seconds": 2}
    result = mod.poll_all_servers(
        base_cfg,
        servers,
        print_timeout=5,
        do_heartbeat=True,
    )
    assert result["ok_count"] == 1
    assert result["fail_count"] == 1
    assert processed == [("https://baytak.baytak.ly", 9)]
    assert any("127.0.0.1" in c[0] for c in calls)
    assert any("baytak.baytak.ly" in c[0] for c in calls)


def test_poll_all_servers_does_not_block_healthy_on_slow_peer(monkeypatch):
    """سيرفر بطيء لا يؤخر جلب المهام من السيرفر السليم أكثر من مهلة قصيرة."""
    import time

    mod = _load_print_agent()

    def fake_api(cfg, method, path, body=None, *, timeout=15):
        if "127.0.0.1" in cfg["server_url"]:
            time.sleep(min(float(timeout), 2.5))
            raise TimeoutError("local slow/unreachable")
        if path.endswith("/jobs"):
            return {"jobs": [{"id": 42}]}
        return {"ok": True}

    processed = []

    def fake_process(cfg, job, *, print_timeout):
        processed.append(job["id"])

    monkeypatch.setattr(mod, "api_request", fake_api)
    monkeypatch.setattr(mod, "process_job", fake_process)

    servers = [
        {"url": "http://127.0.0.1:8011", "agent_token": "local"},
        {"url": "https://baytak.baytak.ly", "agent_token": "online"},
    ]
    started = time.monotonic()
    result = mod.poll_all_servers(
        {"server_poll_timeout_seconds": 2.5},
        servers,
        print_timeout=5,
        do_heartbeat=False,
    )
    elapsed = time.monotonic() - started
    assert result["ok_count"] == 1
    assert processed == [42]
    # متوازي: يجب ألا يتراكم انتظار السيرفرين
    assert elapsed < 4.0
