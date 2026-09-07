"""Backend tests for iteration 11: activity overview, stock-sync schedule, bulk-done notification."""
import os
import time
import requests
from pathlib import Path


def _load_backend_url() -> str:
    if os.environ.get("REACT_APP_BACKEND_URL"):
        return os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
    env_path = Path("/app/frontend/.env")
    for line in env_path.read_text().splitlines():
        if line.startswith("REACT_APP_BACKEND_URL="):
            return line.split("=", 1)[1].strip().rstrip("/")
    raise RuntimeError("REACT_APP_BACKEND_URL not found")


BASE = _load_backend_url()


def _get(path, **kw):
    return requests.get(f"{BASE}{path}", timeout=60, **kw)


def _put(path, **kw):
    return requests.put(f"{BASE}{path}", timeout=60, **kw)


def _post(path, **kw):
    return requests.post(f"{BASE}{path}", timeout=60, **kw)


# ---------------------------------------------------------------- non-regression
def test_dashboard_stats():
    r = _get("/api/dashboard/stats")
    assert r.status_code == 200, r.text


def test_bling_connected():
    r = _get("/api/bling/status")
    assert r.status_code == 200
    assert r.json().get("connected") is True


# ---------------------------------------------------------------- activity overview
def test_activity_overview_shape():
    r = _get("/api/activity/overview")
    assert r.status_code == 200, r.text
    data = r.json()
    assert "bulk_job" in data
    bj = data["bulk_job"]
    for k in ("order", "resumed", "missing_ids_count", "missing_ids"):
        assert k in bj, f"bulk_job missing key {k}"
    ss = data["stock_sync"]
    for k in ("running", "last_run", "schedule"):
        assert k in ss
    sched = ss["schedule"]
    for k in ("enabled", "time", "tz", "next_run_at"):
        assert k in sched
    w = data["worker"]
    for k in ("pending", "processing", "done", "running", "last_tick", "current_skus"):
        assert k in w
    assert "johndrop_ids" in data
    assert isinstance(data["notifications"], list)
    assert isinstance(data["recent_logs"], list)


# ---------------------------------------------------------------- schedule PUT/GET
def test_schedule_put_valid_and_read():
    r = _put("/api/stock-sync/schedule", json={"enabled": True, "time": "23:45", "tz": "America/Sao_Paulo"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True
    assert body["time"] == "23:45"
    assert body["next_run_at"], "next_run_at must be non-null when enabled"

    r2 = _get("/api/stock-sync/schedule")
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["enabled"] is True and b2["time"] == "23:45"


def test_schedule_put_invalid_time():
    r = _put("/api/stock-sync/schedule", json={"enabled": True, "time": "99:99", "tz": "America/Sao_Paulo"})
    assert r.status_code == 400


# ---------------------------------------------------------------- bulk done notification
def test_bulk_done_notification_flow():
    # kick off a small supplier_stores bulk run
    payload = {
        "product_ids": [16683835458, 16683836927],
        "mode": "supplier_stores",
        "order": "asc",
    }
    r = _post("/api/bling/enrich-bulk", json=payload)
    assert r.status_code == 200, r.text

    # poll bulk-job until done (max ~90s)
    deadline = time.time() + 90
    state = None
    while time.time() < deadline:
        j = _get("/api/bling/bulk-job").json()
        state = j.get("state")
        if state in ("done", "error", "stopped"):
            break
        time.sleep(3)
    assert state == "done", f"job did not finish, state={state}"

    # check notifications
    r = _get("/api/activity/notifications", params={"unread_only": "true"})
    assert r.status_code == 200
    items = r.json()["items"]
    bulk_done = [n for n in items if n.get("type") == "bulk_done"]
    assert bulk_done, "no bulk_done notification found"
    n = bulk_done[0]
    assert "concluído" in n["title"] or "concluido" in n["title"].lower()
    assert "Fornecedor + Multiloja" in n["title"]
    assert isinstance(n["details"].get("missing_ids_count"), int)

    # mark one as read
    rid = n["id"]
    r = _post(f"/api/activity/notifications/{rid}/read")
    assert r.status_code == 200 and r.json().get("ok") is True

    # verify it no longer appears in unread
    r = _get("/api/activity/notifications", params={"unread_only": "true"})
    ids_after = [x["id"] for x in r.json()["items"]]
    assert rid not in ids_after

    # mark all read
    r = _post("/api/activity/notifications/read-all")
    assert r.status_code == 200 and r.json().get("ok") is True


# ---------------------------------------------------------------- cleanup: disable schedule
def test_z_disable_schedule_final():
    """Runs last (alphabetical z_) to restore disabled state."""
    r = _put("/api/stock-sync/schedule", json={"enabled": False, "time": "06:00", "tz": "America/Sao_Paulo"})
    assert r.status_code == 200
    assert r.json()["enabled"] is False
