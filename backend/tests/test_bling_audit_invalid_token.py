import asyncio
import pathlib
import sys

from fastapi import HTTPException

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import bling_audit as audit


def test_friendly_invalid_token_message():
    err = HTTPException(status_code=401, detail='{"error":{"type":"invalid_token","message":"invalid_token"}}')
    assert "reconecte" in audit._friendly_bling_error(err).lower()
    assert "invalid_token" not in audit._friendly_bling_error(err)


def test_friendly_unauthorized_401_message():
    err = HTTPException(status_code=401, detail="Unauthorized")
    assert "reconecte" in audit._friendly_bling_error(err).lower()
    assert "Unauthorized" not in audit._friendly_bling_error(err)


def test_friendly_temporary_bling_error_keeps_connection_message():
    err = HTTPException(status_code=503, detail="Bling temporariamente indisponível ao renovar token; conexão mantida")
    msg = audit._friendly_bling_error(err)
    assert "conexão mantida" in msg.lower()
    assert "reconecte" not in msg.lower()


def test_preview_background_converts_401_to_reconnect_message(monkeypatch):
    async def fetch(_max_products):
        raise HTTPException(status_code=401, detail='{"error":{"type":"invalid_token","message":"invalid_token"}}')

    async def log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(audit, "_fetch_full_products", fetch)
    monkeypatch.setattr(audit, "add_log", log)
    monkeypatch.setattr(audit, "audit_state", audit.AuditState())
    asyncio.run(audit._run_preview(audit.AuditStartRequest(full_catalog=True, max_products=10)))
    assert audit.audit_state.state == "error"
    assert "reconecte" in audit.audit_state.message.lower()
    assert "invalid_token" not in audit.audit_state.message


def test_safe_apply_background_still_allows_unit_patch_without_preflight(monkeypatch):
    captured = []

    class Cursor:
        def limit(self, _n):
            return self

        async def to_list(self, _n):
            return [{"id": "A", "product_id": 10, "sku": "SKU", "safe_actions": [{"type": "condicao", "to": 1}]}]

    class Collection:
        def find(self, *_args, **_kwargs):
            return Cursor()

        async def update_one(self, *_args, **_kwargs):
            return None

    async def fetch(_pid):
        return {"condicao": 0, "marca": "Acme"}

    async def request(method, path, **kwargs):
        captured.append((method, path, kwargs["json"]))
        class Resp:
            status_code = 200
        return Resp()

    async def log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(audit, "db", type("DB", (), {"bling_audit_issues": Collection()})())
    monkeypatch.setattr(audit.bling_enrichment, "_fetch_bling_product_full", fetch)
    monkeypatch.setattr(audit.bling_service, "bling_request", request)
    monkeypatch.setattr(audit, "add_log", log)
    monkeypatch.setattr(audit, "audit_state", audit.AuditState())
    asyncio.run(audit._run_apply_safe(audit.ApplySafeRequest(max_products=1)))
    assert captured == [("PATCH", "/produtos/10", {"condicao": 1})]


def test_safe_apply_propagates_token_error(monkeypatch):
    class Cursor:
        def limit(self, _n):
            return self

        async def to_list(self, _n):
            return [{"id": "A", "product_id": 10, "sku": "SKU", "safe_actions": [{"type": "condicao", "to": 1}]}]

    class Collection:
        def find(self, *_args, **_kwargs):
            return Cursor()

        async def update_one(self, *_args, **_kwargs):
            return None

    async def fetch(_pid):
        raise HTTPException(status_code=401, detail="Unauthorized")

    monkeypatch.setattr(audit, "db", type("DB", (), {"bling_audit_issues": Collection()})())
    monkeypatch.setattr(audit.bling_enrichment, "_fetch_bling_product_full", fetch)
    monkeypatch.setattr(audit, "audit_state", audit.AuditState())
    asyncio.run(audit._run_apply_safe(audit.ApplySafeRequest(max_products=1)))
    assert audit.audit_state.state == "error"
    assert "reconecte" in audit.audit_state.message.lower()
    assert audit.audit_state.failed == 1