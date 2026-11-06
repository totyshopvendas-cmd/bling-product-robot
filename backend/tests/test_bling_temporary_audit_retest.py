"""Transient audit classification and queue-abort regression; Bling/DB/logs MOCKED."""
import asyncio
import pathlib
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
import bling_audit as audit


# Preserve both service messages, including the formerly ambiguous 'token Bling'.
@pytest.mark.parametrize("error", [
    HTTPException(503, "Bling temporariamente indisponível ao renovar token; conexão mantida"),
    HTTPException(503, "Falha temporária ao renovar token Bling; conexão mantida"),
    HTTPException(502, "Bling recusou a chamada mesmo após renovar token; conexão mantida, tente novamente"),
    HTTPException(502, "Bling refresh temporariamente indisponível: TEST_network"),
    RuntimeError("Bling temporariamente indisponível; conexão mantida"),
])
def test_temporary_error_is_blocking_but_not_auth(error):
    message = audit._friendly_bling_error(error)
    expected = str(error.detail) if isinstance(error, HTTPException) else str(error)
    assert message == expected
    assert "reconecte" not in message.lower()
    assert audit._is_bling_auth_error(error) is False
    assert audit._is_bling_blocking_error(error) is True


# Two pending items prove temporary fetch/PATCH failures stop work without writes.
@pytest.mark.parametrize("stage", ["fetch", "patch"])
@pytest.mark.parametrize("status", [502, 503])
def test_temporary_failure_stops_safe_queue(monkeypatch, stage, status):
    fetched, patched, updates, logs = [], [], [], []
    detail = "Falha temporária ao renovar token Bling; conexão mantida"
    docs = [{"id": f"TEST_{pid}", "product_id": pid, "sku": f"TEST_{pid}",
             "safe_actions": [{"type": "condicao", "to": 1}]} for pid in (1, 2)]

    class Cursor:
        def limit(self, _limit):
            return self

        async def to_list(self, _limit):
            return docs

    class Collection:
        def find(self, *_args):
            return Cursor()

        async def update_one(self, *args, **kwargs):
            updates.append((args, kwargs))

    async def fetch(pid):
        fetched.append(pid)
        if stage == "fetch":
            raise HTTPException(status, detail)
        return {"condicao": 0}

    async def request(method, path, **kwargs):
        patched.append((method, path, kwargs["json"]))
        raise HTTPException(status, detail)

    async def log(level, message):
        logs.append((level, message))

    monkeypatch.setattr(audit, "db", SimpleNamespace(bling_audit_issues=Collection()))
    monkeypatch.setattr(audit, "audit_state", audit.AuditState())
    monkeypatch.setattr(audit.bling_enrichment, "_fetch_bling_product_full", fetch)
    monkeypatch.setattr(audit.bling_service, "bling_request", request)
    monkeypatch.setattr(audit, "add_log", log)
    asyncio.run(audit._run_apply_safe(audit.ApplySafeRequest(max_products=2)))
    state = audit.audit_state.to_dict()
    assert state["state"] == "error"
    assert state["message"] == detail
    assert "reconecte" not in state["message"].lower()
    assert state["failed"] == 1 and state["safe_applied"] == 0
    assert state["finished_at"] is not None
    assert fetched == [1]
    assert len(patched) == (1 if stage == "patch" else 0)
    assert updates == [] and logs == []


# Syntax-only deploy check; no startup hooks, installation or deployment invoked.
def test_affected_modules_compile():
    for filename in ("bling_audit.py", "bling_service.py", "server.py"):
        compile((BACKEND / filename).read_text(), filename, "exec")