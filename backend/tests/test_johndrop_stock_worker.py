"""Regression tests for JohnDrop identification and stock-only retries."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import enrich_worker
import johndrop_stock


def test_johndrop_is_identified_from_queue_source_identifier():
    assert enrich_worker._is_johndrop_item({"johndrop_id": "219732"}) is True


def test_johndrop_is_identified_from_bling_observations():
    assert enrich_worker._is_johndrop_item({}, {"observacoes": "Integração Jonhdrop id : 219732"}) is True


def test_johndrop_is_identified_from_bling_supplier_shapes():
    assert enrich_worker._is_johndrop_item({}, {"fornecedores": [{"fornecedor": {"nome": "JONH VARIEDADES"}}]})
    assert enrich_worker._is_johndrop_item({}, {"fornecedor": {"nome": "John Variedades"}})


def test_manual_johndrop_queue_items_remain_identifiable_for_retry():
    assert enrich_worker._is_johndrop_item({"source": "manual_johndrop"})
    assert enrich_worker._is_johndrop_item({"stock_sync_johndrop": True})


def test_unrelated_bling_supplier_is_not_classified_as_johndrop():
    assert not enrich_worker._is_johndrop_item({}, {"observacoes": "Cadastro manual", "fornecedores": [{"fornecedor": {"nome": "OUTRO FORNECEDOR"}}]})


def test_parse_stock_keeps_zero_and_rejects_missing():
    assert johndrop_stock._parse_stock("0") == 0
    assert johndrop_stock._parse_stock("1.234") == 1234
    assert johndrop_stock._parse_stock("") is None


def test_variation_stock_failure_does_not_claim_success_or_zero_parent(monkeypatch):
    calls = []
    async def fake_post(pid, qty, _description):
        calls.append((pid, qty))
        return pid != 12
    monkeypatch.setattr(johndrop_stock, "_post_balance", fake_post)
    product = {"id": 10, "codigo": "SKU", "formato": "V", "variacoes": [
        {"id": 11, "variacao": {"nome": "Cor:Azul"}},
        {"id": 12, "variacao": {"nome": "Cor:Preto"}},
    ]}
    result = asyncio.run(johndrop_stock._apply_stock(product, 8, ""))
    assert result["ok"] is False
    assert (10, 0) not in calls


def test_stock_retry_keeps_enrichment_done_and_retries_only_stock(monkeypatch):
    item = {"sku": "SKU-1", "status": "done", "stock_sync_status": "pending", "stock_sync_johndrop": True}
    calls = []
    class Cursor:
        def sort(self, *_args): return self
        async def to_list(self, _limit): return [item]
    class PendingCollection:
        def find(self, *_args): return Cursor()
        async def update_one(self, _query, update):
            calls.append(update)
            return type("Result", (), {"modified_count": 1})()
    class RawCollection:
        async def find_one(self, *_args): return {"raw_description": "descrição original"}
    monkeypatch.setattr(enrich_worker.db, "enrich_pending", PendingCollection())
    monkeypatch.setattr(enrich_worker.db, "product_raw", RawCollection())
    async def stock_only(_item, raw_description):
        assert raw_description == "descrição original"
        return {"ok": False, "reason": "Bling indisponível"}
    monkeypatch.setattr(enrich_worker, "_apply_johndrop_stock", stock_only)
    asyncio.run(enrich_worker._retry_pending_stock_syncs())
    assert len(calls) == 2
    assert calls[-1]["$set"]["stock_sync_status"] == "pending"
    assert calls[-1]["$inc"]["stock_sync_attempts"] == 1
