import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from bling_audit import _field_gaps, _suspect_wrong


def test_audit_detects_safe_brand_and_marketplace_gaps():
    product = {
        "id": 123,
        "codigo": "SKU-1",
        "nome": "Garrafa térmica inox",
        "marca": "Generico",
        "descricaoCurta": "curta",
        "dimensoes": {},
        "midia": {"imagens": {}},
    }
    gaps = _field_gaps(product)
    assert "marca" not in gaps
    assert "peso" in gaps
    assert "medidas" in gaps
    assert "imagem" in gaps


def test_audit_suspects_wrong_product_name_mismatch():
    product = {"codigo": "ABC-1", "nome": "Fone Bluetooth Sem Fio", "id": 1}
    raw = {"sku": "ABC-1", "raw_title": "Lancheira Marmita Infantil Escolar"}
    reasons = _suspect_wrong(product, raw, None)
    assert any("não combinar" in r for r in reasons)


def test_audit_does_not_flag_matching_source_name():
    product = {"codigo": "ABC-1", "nome": "Lancheira Infantil Escolar Rosa", "id": 1}
    raw = {"sku": "ABC-1", "raw_title": "Lancheira Marmita Infantil Escolar"}
    assert _suspect_wrong(product, raw, None) == []