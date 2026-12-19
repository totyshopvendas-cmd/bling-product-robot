"""Unit tests for stock_sync — variation distribution logic and supplier item
deduplication. Does NOT touch any live JohnDrop/Bling API."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import asyncio
import pytest

import stock_sync
from stock_sync import _distribute_among_variations, _norm, _stock_qty


def test_distribute_even_split_no_explicit():
    """Total=90 across 3 vars without explicit info → 30/30/30."""
    out = _distribute_among_variations(90, ["Preto", "Cinza", "Vermelho"], {})
    assert out == {"Preto": 30, "Cinza": 30, "Vermelho": 30}


def test_distribute_with_remainder():
    """Total=100 across 3 → 34/33/33 (extra goes to first)."""
    out = _distribute_among_variations(100, ["A", "B", "C"], {})
    assert sum(out.values()) == 100
    assert out["A"] == 34
    assert out["B"] == 33
    assert out["C"] == 33


def test_distribute_with_esgotado():
    """Cor esgotada (qty=0 explícito) e duas dividem o resto."""
    out = _distribute_among_variations(60, ["Preto", "Cinza", "Vermelho"], {"Cinza": 0})
    assert out["Cinza"] == 0
    assert out["Preto"] + out["Vermelho"] == 60
    assert out["Preto"] == 30 and out["Vermelho"] == 30


def test_distribute_with_explicit_number():
    """Cinza tem número específico, restante divide o que sobra."""
    out = _distribute_among_variations(100, ["Preto", "Cinza", "Vermelho"], {"Cinza": 20})
    assert out["Cinza"] == 20
    assert out["Preto"] + out["Vermelho"] == 80


def test_distribute_mixed_esgotado_and_explicit():
    out = _distribute_among_variations(50, ["A", "B", "C", "D"], {"A": 10, "B": 0})
    assert out["A"] == 10
    assert out["B"] == 0
    assert out["C"] + out["D"] == 40
    assert out["C"] == 20 and out["D"] == 20


def test_distribute_zero_total():
    """Total=0 deve zerar todas as variações."""
    out = _distribute_among_variations(0, ["Preto", "Cinza"], {})
    assert out == {"Preto": 0, "Cinza": 0}


def test_distribute_all_explicit_exceeds_total():
    """Se a soma explícita excede o total, restantes pegam 0 (não negativo)."""
    out = _distribute_among_variations(50, ["A", "B", "C"], {"A": 30, "B": 30})
    # explícito A+B = 60 > 50; restante=max(0, 50-60)=0 para C
    assert out["A"] == 30
    assert out["B"] == 30
    assert out["C"] == 0


def test_distribute_single_variation():
    out = _distribute_among_variations(75, ["Único"], {})
    assert out == {"Único": 75}


def test_stock_qty_prefers_virtual_and_accepts_fallback():
    assert _stock_qty({"estoque": {"saldoVirtualTotal": 7, "saldoFisicoTotal": 9}}) == 7
    assert _stock_qty({"estoque": {"saldoFisicoTotal": "4"}}) == 4
    assert _stock_qty({"estoque": {"saldoVirtualTotal": "invalido"}}) is None


def test_norm_removes_accents_and_case():
    assert _norm("Prata com pulseira Laranja") == "pratacompulseiralaranja"
    assert _norm("  CINZA  ") == "cinza"


def test_simple_product_unchanged_does_not_write(monkeypatch):
    async def find(_sku):
        return {"id": 10, "formato": "S", "estoque": {"saldoVirtualTotal": 5}, "preco": 20}

    async def must_not_write(*args, **kwargs):
        raise AssertionError("modo seguro não pode escrever no Bling")

    monkeypatch.setattr(stock_sync, "_find_bling_product", find)
    monkeypatch.setattr(stock_sync, "_set_simple_stock", must_not_write)
    monkeypatch.setattr(stock_sync, "_patch_price", must_not_write)
    report = asyncio.run(stock_sync.sync_one_sku(
        {"sku": "SKU-1", "stock": 5, "price": 20}, safe_mode=True,
    ))
    assert report["unchanged"] is True
    assert report["planned_updates"] == 0


def test_simple_product_safe_mode_plans_stock_and_price(monkeypatch):
    async def find(_sku):
        return {"id": 10, "formato": "S", "estoque": {"saldoVirtualTotal": 2}, "preco": 20}

    async def must_not_write(*args, **kwargs):
        raise AssertionError("modo seguro não pode escrever no Bling")

    monkeypatch.setattr(stock_sync, "_find_bling_product", find)
    monkeypatch.setattr(stock_sync, "_set_simple_stock", must_not_write)
    monkeypatch.setattr(stock_sync, "_patch_price", must_not_write)
    report = asyncio.run(stock_sync.sync_one_sku(
        {"sku": "SKU-1", "stock": 5, "price": 25}, safe_mode=True,
    ))
    assert report["planned_updates"] == 2
    assert report["stock_applied"] is False
    assert report["price_applied"] is False


def test_variations_safe_mode_plans_explicit_child_and_parent(monkeypatch):
    writes = []

    async def no_write(ids, qty):
        writes.append((ids, qty))

    monkeypatch.setattr(stock_sync, "_set_children_stock", no_write)
    monkeypatch.setattr(stock_sync, "_get_default_deposito_id", lambda: 1)
    parent = {
        "id": 100,
        "estoque": {"saldoVirtualTotal": 10},
        "variacoes": [
            {"id": 101, "nome": "Produto - Preto", "estoque": {"saldoVirtualTotal": 0}},
            {"id": 102, "nome": "Produto - Cinza", "estoque": {"saldoVirtualTotal": 0}},
        ],
    }
    result = asyncio.run(stock_sync._apply_to_variations(
        parent, 10, "Disponível nas cores: Preto, Cinza\nPreto: 7\nCinza: 3",
        safe_mode=True,
    ))
    assert result["distributed"] == {"Preto": 7, "Cinza": 3}
    assert result["planned"] == 3  # duas filhas + pai
    assert writes == []
