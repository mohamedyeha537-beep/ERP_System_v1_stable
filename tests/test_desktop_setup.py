"""إعداد الديسكتوب لا يكتب أسراراً في غير ملف البيئة، ويصفّر أرصدة العملاء."""

from modules.sync.desktop_config import (
    render_desktop_env,
    strip_money,
    validate_server_url,
    validate_site_id,
)


def test_server_url_accepts_chosen_host():
    assert validate_server_url("https://pos.baytak.ly/") == "https://pos.baytak.ly"
    assert validate_server_url("http://192.168.1.20:8011") == "http://192.168.1.20:8011"


def test_server_url_rejects_empty_scheme():
    try:
        validate_server_url("pos.baytak.ly")
    except ValueError:
        return
    raise AssertionError("expected rejection")


def test_site_id_is_machine_name():
    assert validate_site_id("reception-1") == "reception-1"
    try:
        validate_site_id("استقبال")
    except ValueError:
        return
    raise AssertionError("expected rejection")


def test_env_links_sqlite_desktop_to_server():
    body = render_desktop_env(
        server_url="https://baytak.baytak.ly",
        site_id="desk-2",
        api_key="a" * 24,
        admin_password="local-pass",
        secret_key="s" * 32,
    )
    assert "DATABASE_URL=sqlite:///./desktop/data/pos.db" in body
    assert "ONLINE_SYNC_URL=https://baytak.baytak.ly" in body
    assert "SYNC_SITE_ID=desk-2" in body
    assert "DESKTOP_BOOTSTRAP=true" in body
    assert "POS_PORT=8021" in body
    assert "POS_SKIP_STALE_KILL=1" in body


def test_customer_wallet_is_not_copied():
    row = strip_money(
        "customers",
        {"id": 4, "name": "ضيف", "wallet_balance": "4811", "points_balance": "9", "total_spent": "100"},
    )
    assert row["name"] == "ضيف"
    assert row["wallet_balance"] == "0"
    assert row["points_balance"] == "0"
    assert row["total_spent"] == "0"
