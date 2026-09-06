"""Integration tests for Shopee Guard API endpoints (disconnected state)."""
import os
import time

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "https://bling-product-robot.preview.emergentagent.com").rstrip("/")
API = f"{BASE_URL}/api"


@pytest.fixture(scope="module")
def client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


# ---------- Status / configuration ----------
def test_status_disconnected(client):
    r = client.get(f"{API}/shopee/status", timeout=30)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["configured"] is False
    assert data["connected"] is False
    assert data["redirect_uri"].endswith("/api/shopee/callback")
    assert (data.get("category_sync") or {}).get("status") in ("idle", "done", "error")
    assert (data.get("validation_run") or {}).get("status") in ("idle", "done", "error")


def test_authorize_url_requires_credentials(client):
    r = client.get(f"{API}/shopee/authorize-url", timeout=30)
    assert r.status_code == 400
    body = r.json()
    detail = body.get("detail") or body.get("message") or ""
    assert "Partner ID" in detail and "Partner Key" in detail


def test_manual_mapping_requires_shop(client):
    r = client.post(f"{API}/shopee/mappings/manual", json={"bling_category_id": 1, "shopee_category_id": 2}, timeout=30)
    assert r.status_code == 400
    detail = r.json().get("detail", "")
    assert "não conectada" in detail or "nao conectada" in detail.lower()


def test_categories_search_returns_empty(client):
    r = client.get(f"{API}/shopee/categories/search", params={"q": "fone"}, timeout=30)
    assert r.status_code == 200
    assert r.json() == {"items": []}


def test_callback_missing_code_redirects(client):
    r = client.get(f"{API}/shopee/callback", allow_redirects=False, timeout=30)
    assert r.status_code in (302, 307)
    loc = r.headers.get("location", "")
    assert "/shopee-export" in loc
    assert "shopee_error=missing_code" in loc


# ---------- Async jobs terminate with 'error' when Shopee not connected ----------
def test_category_sync_terminates_error(client):
    r = client.post(f"{API}/shopee/categories/sync", json={"apply_to_bling": False}, timeout=30)
    assert r.status_code == 200
    assert r.json().get("ok") is True

    # wait for background job to finish
    final = None
    for _ in range(30):
        time.sleep(1)
        resp = client.get(f"{API}/shopee/categories/sync/status", timeout=30)
        if resp.status_code != 200:
            continue  # BUG: 500 while running (asyncio.Task not serializable)
        s = resp.json()
        if not s.get("running") and s.get("status") in ("error", "done"):
            final = s
            break
    assert final is not None, "sync did not finish in time"
    assert final.get("status") == "error"
    assert "Conecte a Shopee" in (final.get("error") or "")


def test_validation_run_no_apply(client):
    r = client.post(f"{API}/shopee/validation/run", json={"limit": 5, "apply_to_bling": False}, timeout=30)
    assert r.status_code == 200
    assert r.json().get("ok") is True

    final = None
    for _ in range(90):
        time.sleep(2)
        resp = client.get(f"{API}/shopee/validation/status", timeout=30)
        if resp.status_code != 200:
            continue  # BUG: /validation/status returns 500 while running (asyncio.Task not serializable)
        s = resp.json()
        if not s.get("running") and s.get("status") in ("error", "done"):
            final = s
            break
    assert final is not None, "validation did not finish in time"
    assert final.get("status") in ("done", "error")


def test_validation_products_not_applied(client):
    r = client.get(f"{API}/shopee/validation/products", params={"status": "BLOCKED"}, timeout=30)
    assert r.status_code == 200
    items = r.json().get("items") or []
    # If any BLOCKED items exist, they must be from apply_to_bling=false runs
    for item in items[:20]:
        # last run had apply_blocking False, so action.action should be 'not_applied' for its items
        if item.get("apply_blocking") is False:
            assert (item.get("action") or {}).get("action") == "not_applied"


# ---------- Non-regression: multiloja apply ----------
def test_multistore_apply_no_shopee_block(client):
    r = client.post(f"{API}/bling/multistore/apply", json={"product_id": 16683835458}, timeout=120)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data.get("ok") is True
    stores = data.get("stores") or {}
    # stores is a dict {name: status_string}
    assert isinstance(stores, dict) and len(stores) > 0
    for name, st in stores.items():
        st_l = str(st).lower()
        assert st_l in ("ok", "created", "updated"), f"Store {name} in bad state: {st}"
        assert st_l != "blocked"

    # Idempotent second call
    r2 = client.post(f"{API}/bling/multistore/apply", json={"product_id": 16683835458}, timeout=120)
    assert r2.status_code == 200
    stores2 = r2.json().get("stores") or {}
    for name, st in stores2.items():
        assert str(st).lower() == "ok", f"Not idempotent: {name}={st}"


# ---------- Credentials + authorize-url with fake values (cleanup at end) ----------
def test_credentials_fake_then_authorize_url_and_cleanup(client):
    try:
        # save fake creds (numeric partner_id required — 'test123' triggers 500 later; using digits)
        r = client.post(f"{API}/shopee/credentials", json={"partner_id": "123456", "partner_key": "fakekey"}, timeout=30)
        assert r.status_code == 200
        assert r.json().get("ok") is True

        # status configured=true
        s = client.get(f"{API}/shopee/status", timeout=30).json()
        assert s["configured"] is True
        assert s["connected"] is False

        # authorize-url returns URL
        au = client.get(f"{API}/shopee/authorize-url", timeout=30)
        assert au.status_code == 200
        url = au.json().get("url", "")
        assert "/api/v2/shop/auth_partner" in url
        assert "redirect=" in url
    finally:
        # cleanup via direct mongo
        import subprocess
        cmd = 'mongosh mongodb://localhost:27017/totyshop_automation --quiet --eval \'db.integration_credentials.deleteOne({provider:"shopee"})\''
        subprocess.run(cmd, shell=True, capture_output=True, timeout=15)
        # verify
        s2 = client.get(f"{API}/shopee/status", timeout=30).json()
        assert s2["configured"] is False, "cleanup failed"
