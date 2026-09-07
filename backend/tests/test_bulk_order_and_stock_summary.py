"""Regressão: resumo legível do Sync de Estoque e lote completo sem IA."""
from bulk_enrichment import _has_content
from stock_sync import _current_stock, _summary_text


def test_summary_text_stock_and_price_change():
    rep = {"found_in_bling": True, "stock": 20, "stock_was": 12, "stock_applied": True,
           "distribution": {"Preto": 10, "Rosa": 10}, "price": 12.0, "price_was": 9.9, "price_applied": True}
    txt = _summary_text(rep)
    assert "Estoque 12 → 20" in txt
    assert "Preto 10" in txt
    assert "Preço R$ 9,90 → R$ 12,00" in txt


def test_summary_text_unchanged():
    rep = {"found_in_bling": True, "stock": 20, "stock_was": 20, "stock_unchanged": True, "price": 9.9}
    txt = _summary_text(rep)
    assert "já estava em 20" in txt
    assert "Preço já estava" in txt


def test_summary_text_not_in_bling():
    assert "Sem cadastro" in _summary_text({"error": "not_in_bling"})


def test_current_stock_reads_virtual_total():
    assert _current_stock({"estoque": {"saldoVirtualTotal": 7}}) == 7
    assert _current_stock({"estoque": {}}) is None


def test_has_content_requires_both_descriptions():
    assert _has_content({"descricaoCurta": "x", "descricaoComplementar": "y"}) is True
    assert _has_content({"descricaoCurta": "x", "descricaoComplementar": ""}) is False
