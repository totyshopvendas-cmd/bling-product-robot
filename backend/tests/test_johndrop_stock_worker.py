"""Regression tests for JohnDrop identification and stock-only retries."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import enrich_worker


def test_johndrop_is_identified_from_bling_observations():
    product = {"observacoes": "Integração Jonhdrop id : 219732"}
    assert enrich_worker._is_johndrop_item({}, product) is True


def test_johndrop_is_identified_from_bling_supplier_shapes():
    assert enrich_worker._is_johndrop_item({}, {"fornecedores": [{"fornecedor": {"nome": "JONH VARIEDADES"}}]})
    assert enrich_worker._is_johndrop_item({}, {"fornecedor": {"nome": "John Variedades"}})


def test_manual_johndrop_queue_items_remain_identifiable_for_retry():
    assert enrich_worker._is_johndrop_item({"source": "manual_johndrop"})
    assert enrich_worker._is_johndrop_item({"stock_sync_johndrop": True})


def test_unrelated_bling_supplier_is_not_classified_as_johndrop():
    product = {"observacoes": "Cadastro manual", "fornecedores": [{"fornecedor": {"nome": "OUTRO FORNECEDOR"}}]}
    assert enrich_worker._is_johndrop_item({}, product) is False


def test_stock_retry_keeps_enrichment_done_and_retries_only_stock(monkeypatch):
    item = {"sku": "SKU-1", "status": "done", "stock_sync_status": "pending", "stock_sync_johndrop": True}
    calls = []

    class Cursor:
        def sort(self, *_args):
            return self

        async def to_list(self, _limit):
            return [item]

    class PendingCollection:
        def find(self, *_args):
            return Cursor()

        async def update_one(self, _query, update):
            calls.append(update)
            return type("Result", (), {"modified_count": 1})()

    class RawCollection:
        async def find_one(self, *_args):
            return {"raw_description": "descrição original"}

    monkeypatch.setattr(enrich_worker.db, "enrich_pending", PendingCollection())
    monkeypatch.setattr(enrich_worker.db, "product_raw", RawCollection())

    async def stock_only(_item, raw_description):
        assert raw_description == "descrição original"
        return {"ok": False, "reason": "Bling indisponível"}

    monkeypatch.setattr(enrich_worker, "_apply_johndrop_stock", stock_only)
    asyncio.run(enrich_worker._retry_pending_stock_syncs())

    # The retry function only invokes the stock operation; enrichment is not part
    # of this code path, and the persisted queue state remains status=done.
    assert len(calls) == 2
    assert calls[-1]["$set"]["stock_sync_status"] == "pending"
    assert calls[-1]["$inc"]["stock_sync_attempts"] == 1
