import hashlib
import hmac
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import shopee_official_adapter as adapter


def test_authorization_url_is_brazilian_and_does_not_enable_writes():
    config = adapter.ShopeeOfficialConfig(123, "key", "https://example.com/api/shopee/callback")
    url = adapter.build_authorization_url(config, "state-123")
    assert url.startswith("https://open.shopee.com.br/auth?")
    assert "partner_id=123" in url
    assert "auth_type=seller" in url
    assert "response_type=code" in url
    assert "state=state-123" in url
    assert adapter.writes_unlocked() is False


def test_signature_matches_hmac_sha256():
    expected = hmac.new(b"key", b"123/api/v2/product/get_item_base_info1700000000", hashlib.sha256).hexdigest()
    assert adapter.api_signature(123, "key", "/api/v2/product/get_item_base_info", 1700000000) == expected


def test_public_authorization_url_does_not_need_partner_key():
    url = adapter.build_authorization_url_from_values(
        2085556, "https://example.com/api/shopee/official/callback", "csrf-state"
    )
    assert "partner_id=2085556" in url
    assert "redirect_uri=https%3A%2F%2Fexample.com%2Fapi%2Fshopee%2Fofficial%2Fcallback" in url
    assert "state=csrf-state" in url


def test_write_stays_locked_by_default():
    with pytest.raises(adapter.ShopeeSafetyLockError):
        adapter.assert_write_unlocked()
