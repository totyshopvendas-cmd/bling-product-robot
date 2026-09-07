"""Integration tests: POST /api/bling/enrich-bulk with order param + persistence.

Uses live backend (REACT_APP_BACKEND_URL). Bling assumed connected.
Runs a small real enrichment job (3 product IDs) in 'supplier_stores' mode
so IA is not invoked (cheap).
"""
import os
import time
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    # Fallback for local test runs
    with open("/app/frontend/.env") as f:
        for line in f:
            if line.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = line.split("=", 1)[1].strip().rstrip("/")

PRODUCT_IDS = [16683835458, 16683836927, 16683837779]


@pytest.fixture(scope="module")
def api():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


def test_bling_status_connected(api):
    r = api.get(f"{BASE_URL}/api/bling/status", timeout=20)
    assert r.status_code == 200
    data = r.json()
    assert data.get("connected") is True, data


def test_enrich_bulk_invalid_order(api):
    r = api.post(f"{BASE_URL}/api/bling/enrich-bulk",
                 json={"product_ids": PRODUCT_IDS, "mode": "supplier_stores", "order": "xyz"},
                 timeout=30)
    assert r.status_code == 400
    body = r.json()
    txt = (body.get("detail") or body.get("message") or str(body)).lower()
    assert "order" in txt and ("inválido" in txt or "invalid" in txt)


def test_enrich_bulk_default_order_asc(api):
    # Wait until any in-flight job completes, then start default job
    for _ in range(30):
        jr = api.get(f"{BASE_URL}/api/bling/bulk-job", timeout=20)
        if jr.status_code == 200 and (jr.json() or {}).get("state") in ("done", None, "idle"):
            break
        time.sleep(2)
    r = api.post(f"{BASE_URL}/api/bling/enrich-bulk",
                 json={"product_ids": [PRODUCT_IDS[0]], "mode": "supplier_stores"},
                 timeout=30)
    # Either started fresh (200) or busy (409); if 200, order must default to asc
    if r.status_code == 200:
        assert r.json().get("order") == "asc"
    else:
        assert r.status_code == 409, r.text


def test_enrich_bulk_desc_runs_and_persists(api):
    # Wait for any in-flight job to finish, then start our desc job.
    deadline = time.time() + 120
    while time.time() < deadline:
        r = api.post(f"{BASE_URL}/api/bling/enrich-bulk",
                     json={"product_ids": PRODUCT_IDS, "mode": "supplier_stores", "order": "desc"},
                     timeout=30)
        if r.status_code == 200:
            body = r.json()
            assert body.get("ok") is True
            assert body.get("order") == "desc"
            break
        elif r.status_code == 409:
            time.sleep(3)
            continue
        else:
            pytest.fail(f"unexpected status {r.status_code}: {r.text}")
    else:
        pytest.fail("Timed out waiting to start desc job")

    # Poll bulk-job for completion
    deadline = time.time() + 180
    state = None
    job = None
    while time.time() < deadline:
        jr = api.get(f"{BASE_URL}/api/bling/bulk-job", timeout=20)
        assert jr.status_code == 200
        job = jr.json()
        state = job.get("state")
        assert "order" in job, f"job missing 'order' field: {job}"
        assert "resumed" in job, f"job missing 'resumed' field: {job}"
        if state == "done":
            break
        time.sleep(3)

    assert state == "done", f"Job did not finish in 180s: {job}"
    assert job.get("order") == "desc"
    assert job.get("completed") == job.get("total")

    items = job.get("items") or []
    assert len(items) >= 3
    # Filter to our product_ids (job may have more)
    ours = [it for it in items if int(it.get("product_id", 0)) in PRODUCT_IDS]
    assert len(ours) == 3
    # Order by processing sequence: desc means highest id first
    ids_in_order = [int(it["product_id"]) for it in ours]
    # The items list should be in processing order; ensure descending among ours
    assert ids_in_order == sorted(ids_in_order, reverse=True), ids_in_order
    # All success
    for it in ours:
        assert it.get("status") == "success", it


def test_bulk_job_doc_persisted_in_mongo():
    from pymongo import MongoClient
    mongo_url = os.environ.get("MONGO_URL")
    db_name = os.environ.get("DB_NAME")
    if not mongo_url or not db_name:
        # Read from backend/.env
        with open("/app/backend/.env") as f:
            for line in f:
                if line.startswith("MONGO_URL=") and not mongo_url:
                    mongo_url = line.split("=", 1)[1].strip()
                if line.startswith("DB_NAME=") and not db_name:
                    db_name = line.split("=", 1)[1].strip()
    cli = MongoClient(mongo_url.strip('"').strip("'"))
    db = cli[db_name.strip('"').strip("'")]
    doc = db.bulk_jobs.find_one({"state": "done"}, sort=[("finished_at", -1)])
    assert doc is not None, "No bulk_jobs doc with state=done found"
    assert doc.get("completed") == doc.get("total")
    assert "product_ids" in doc
    assert "order" in doc
    assert "items" in doc


def test_stock_sync_status(api):
    r = api.get(f"{BASE_URL}/api/stock-sync/status", timeout=20)
    assert r.status_code == 200
    data = r.json()
    # last_run may be null or an object with status
    lr = data.get("last_run")
    if lr is not None:
        assert "status" in lr
        assert lr["status"] in ("running", "done", "interrupted", "error", "idle")


def test_multistore_apply_non_regression(api):
    r = api.post(f"{BASE_URL}/api/bling/multistore/apply",
                 json={"product_id": 16683835458},
                 timeout=60)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data.get("ok") is True, data
    stores = data.get("stores") or {}
    assert stores, data
    for name, res in stores.items():
        # stores may be either a status string ("ok") or a dict with ok=True
        if isinstance(res, str):
            assert res == "ok", f"store {name} not ok: {res}"
        else:
            assert res.get("ok") is True, f"store {name} failed: {res}"
