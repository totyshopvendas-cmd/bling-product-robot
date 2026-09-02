"""Tests for JohnDrop IDs cache + Bling supplier/multistore linking feature."""
import os
import time
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    with open("/app/frontend/.env") as f:
        for line in f:
            if line.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = line.split("=", 1)[1].strip().rstrip("/")

TIMEOUT = 120

# Products previously enriched — safe for idempotent re-apply
PROD_KA = 16683835458  # KA-192-5G
PROD_AL = 16683836927  # AL-B1323
PROD_EL = 16683837779  # EL-2727


@pytest.fixture(scope="module")
def client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


# --- Bling status ---
def test_bling_status_connected(client):
    r = client.get(f"{BASE_URL}/api/bling/status", timeout=TIMEOUT)
    assert r.status_code == 200
    data = r.json()
    assert data.get("connected") is True, data


# --- JohnDrop IDs cache ---
def test_johndrop_products_status(client):
    r = client.get(f"{BASE_URL}/api/johndrop/products/status", timeout=TIMEOUT)
    assert r.status_code == 200
    data = r.json()
    assert "total" in data and isinstance(data["total"], int)
    assert data["total"] > 0
    assert "last_refresh_at" in data
    assert "running" in data
    assert "last_error" in data
    print(f"JohnDrop total={data['total']} last_refresh_at={data['last_refresh_at']}")


def test_johndrop_lookup_ka_192(client):
    r = client.get(f"{BASE_URL}/api/johndrop/products/lookup", params={"sku": "KA-192-5G"}, timeout=TIMEOUT)
    assert r.status_code == 200
    data = r.json()
    assert data.get("johndrop_id") == "139252", data


def test_johndrop_refresh_shape(client):
    r = client.post(f"{BASE_URL}/api/johndrop/products/refresh", timeout=TIMEOUT)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data.get("ok") is True
    assert "started" in data
    # Verify status endpoint responds sanely
    s = client.get(f"{BASE_URL}/api/johndrop/products/status", timeout=TIMEOUT).json()
    assert s.get("running") in (True, False)


# --- Multistore apply (idempotent) ---
def test_multistore_apply_success(client):
    r = client.post(f"{BASE_URL}/api/bling/multistore/apply",
                    json={"product_id": PROD_KA}, timeout=TIMEOUT)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data.get("ok") is True
    assert data.get("johndrop_id") == "139252"
    assert data.get("supplier") in ("ok", "updated", "created"), data
    stores = data.get("stores") or {}
    for key in ("Amazon", "Shopee", "Kwai", "Loja Virtual"):
        assert key in stores, f"missing store {key} in {stores}"
        assert stores[key] in ("ok", "created", "updated"), f"{key}={stores[key]}"


def test_multistore_apply_idempotent(client):
    # Second run — should now be all 'ok' with no changes
    r = client.post(f"{BASE_URL}/api/bling/multistore/apply",
                    json={"product_id": PROD_KA}, timeout=TIMEOUT)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data.get("ok") is True
    assert data.get("supplier") == "ok", f"supplier not idempotent: {data.get('supplier')}"
    stores = data.get("stores") or {}
    for k, v in stores.items():
        assert v == "ok", f"store {k} not idempotent: {v}"
    assert data.get("changed") == [], data.get("changed")


def test_multistore_status(client):
    r = client.get(f"{BASE_URL}/api/bling/multistore/status/{PROD_KA}", timeout=TIMEOUT)
    assert r.status_code == 200, r.text
    data = r.json()
    supplier = data.get("supplier") or {}
    assert supplier.get("linked") is True, supplier
    assert supplier.get("codigo") == "139252", supplier
    stores = data.get("stores") or []
    by_name = {s.get("name"): s for s in stores}
    assert set(by_name.keys()) >= {"Amazon", "Shopee", "Kwai", "Loja Virtual"}, by_name
    for name, s in by_name.items():
        assert s.get("linked") is True, f"{name} not linked: {s}"
        assert s.get("fornecedor_loja_id") == 139252, f"{name} fornecedor_loja_id={s.get('fornecedor_loja_id')}"
        assert (s.get("categorias") or 0) > 0, f"{name} categorias={s.get('categorias')}"


def test_multistore_apply_nonexistent(client):
    r = client.post(f"{BASE_URL}/api/bling/multistore/apply",
                    json={"product_id": 1}, timeout=TIMEOUT)
    assert r.status_code == 404, f"{r.status_code}: {r.text[:200]}"


# --- Bulk supplier_stores mode ---
def _wait_bulk_done(client, timeout=90) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"{BASE_URL}/api/bling/bulk-job", timeout=TIMEOUT)
        assert r.status_code == 200
        last = r.json()
        if last.get("state") in ("done", "error", "idle"):
            return last
        time.sleep(2)
    return last or {}


def test_bulk_enrich_supplier_stores_mode(client):
    # Ensure no job running first
    prev = client.get(f"{BASE_URL}/api/bling/bulk-job", timeout=TIMEOUT).json()
    if prev.get("state") == "running":
        _wait_bulk_done(client, timeout=180)

    r = client.post(f"{BASE_URL}/api/bling/enrich-bulk",
                    json={"product_ids": [PROD_AL], "mode": "supplier_stores"},
                    timeout=TIMEOUT)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data.get("ok") is True
    assert data.get("mode") == "supplier_stores"

    final = _wait_bulk_done(client, timeout=120)
    assert final.get("state") == "done", final
    items = final.get("items") or []
    assert len(items) >= 1, items
    it = items[0]
    assert it.get("status") == "success", it
    msg = it.get("message") or ""
    assert "fornecedor=" in msg, msg
    assert "lojas" in msg, msg


def test_bulk_enrich_invalid_mode(client):
    r = client.post(f"{BASE_URL}/api/bling/enrich-bulk",
                    json={"product_ids": [PROD_AL], "mode": "banana"},
                    timeout=TIMEOUT)
    assert r.status_code == 400, f"{r.status_code}: {r.text[:200]}"


def test_bulk_enrich_empty_selection(client):
    r = client.post(f"{BASE_URL}/api/bling/enrich-bulk",
                    json={"product_ids": [], "mode": "supplier_stores"},
                    timeout=TIMEOUT)
    assert r.status_code == 400, f"{r.status_code}: {r.text[:200]}"
