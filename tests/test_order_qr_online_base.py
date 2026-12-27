"""QR للضيوف يجب أن يستخدم رابط أونلاين فقط — لا LAN/أوفلاين."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from modules.settings.service import (
    is_lan_or_loopback_base_url,
    resolve_online_public_base_url,
)


def test_lan_urls_rejected() -> None:
    assert is_lan_or_loopback_base_url("http://192.168.10.82:8011") is True
    assert is_lan_or_loopback_base_url("http://127.0.0.1:8011") is True
    assert is_lan_or_loopback_base_url("http://10.0.0.5/") is True
    assert is_lan_or_loopback_base_url("http://172.16.1.2") is True
    assert is_lan_or_loopback_base_url("https://baytak.baytak.ly") is False
    assert is_lan_or_loopback_base_url("https://pos.baytak.ly/menu") is False


def test_resolve_prefers_public_over_lan_request() -> None:
    db = MagicMock()
    with patch(
        "modules.settings.service.get_public_base_url",
        return_value="https://baytak.baytak.ly",
    ):
        assert resolve_online_public_base_url(db) == "https://baytak.baytak.ly"


def test_resolve_falls_back_to_online_sync_url() -> None:
    db = MagicMock()
    settings = MagicMock()
    settings.online_sync_url = "https://baytak.baytak.ly/"
    with patch(
        "modules.settings.service.get_public_base_url",
        return_value="http://192.168.10.82:8011",
    ), patch("infra.config.get_settings", return_value=settings):
        assert resolve_online_public_base_url(db) == "https://baytak.baytak.ly"


def test_resolve_empty_when_only_lan() -> None:
    db = MagicMock()
    settings = MagicMock()
    settings.online_sync_url = "http://192.168.1.1:8011"
    with patch(
        "modules.settings.service.get_public_base_url",
        return_value="http://127.0.0.1:8011",
    ), patch("infra.config.get_settings", return_value=settings):
        assert resolve_online_public_base_url(db) == ""


def test_order_qr_base_never_uses_request_lan() -> None:
    from modules.order_qr.router_web import _base_from_db

    db = MagicMock()
    request = MagicMock()
    request.base_url = "http://192.168.10.82:8011/"
    with patch(
        "modules.settings.service.resolve_online_public_base_url",
        return_value="",
    ):
        assert _base_from_db(db, request) == ""
