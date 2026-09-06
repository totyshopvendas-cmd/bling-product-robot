"""Regression tests for Shopee export guard."""
from shopee_guard import _flatten_categories, _score_mapping, _validation_rules


def _product(**overrides):
    base = {
        "nome": "Power Bank Portátil 10000mah",
        "codigo": "PB-10000",
        "marca": "Genérico",
        "preco": 89.9,
        "estoque": 12,
        "pesoLiquido": 0.32,
        "alturaProduto": 14,
        "larguraProduto": 7,
        "profundidadeProduto": 2,
        "midia": {"imagens": {"internas": [{"url": "1.jpg"}], "externas": []}},
        "variacoes": [],
    }
    base.update(overrides)
    return base


def test_flatten_categories_marks_leaf_nodes():
    data = [{
        "category_id": 1,
        "display_category_name": "Eletrônicos",
        "children": [{
            "category_id": 2,
            "display_category_name": "Power Banks",
            "children": [],
        }],
    }]
    flat = _flatten_categories(data)
    parent = next(item for item in flat if item["category_id"] == 1)
    leaf = next(item for item in flat if item["category_id"] == 2)
    assert parent["is_leaf"] is False
    assert leaf["is_leaf"] is True
    assert leaf["path"] == "Eletrônicos > Power Banks"


def test_flatten_flat_list_builds_path_and_leaf_from_parent_ids():
    data = [
        {"category_id": 1, "parent_category_id": 0, "display_category_name": "Eletrônicos", "has_children": True},
        {"category_id": 2, "parent_category_id": 1, "display_category_name": "Áudio", "has_children": True},
        {"category_id": 3, "parent_category_id": 2, "display_category_name": "Fones de Ouvido", "has_children": False},
    ]
    flat = {f["category_id"]: f for f in _flatten_categories(data)}
    assert flat[3]["path"] == "Eletrônicos > Áudio > Fones de Ouvido"
    assert flat[3]["is_leaf"] is True
    assert flat[2]["is_leaf"] is False


def test_prohibited_keywords_use_word_boundaries():
    ok, _ = _validation_rules(_product(nome="Armário Organizador Multiuso"), {"shopee_category_id": 1, "shopee_is_leaf": True}, None)
    bad, _ = _validation_rules(_product(nome="Réplica de Arma Airsoft"), {"shopee_category_id": 1, "shopee_is_leaf": True}, None)
    assert not any("arma" in r.lower() for r in ok)
    assert any("arma" in r.lower() for r in bad)


def test_non_leaf_mapping_is_blocked():
    reasons, _ = _validation_rules(_product(), {"shopee_category_id": 1, "shopee_is_leaf": False}, None)
    assert any("folha" in r for r in reasons)


def test_score_mapping_prefers_exact_semantic_match():
    good = _score_mapping("Power Banks", "Power Banks", "Eletrônicos > Power Banks")
    bad = _score_mapping("Power Banks", "Mouse Gamer", "Informática > Mouse")
    assert good > bad
    assert good >= 0.5


def test_validation_rules_block_when_core_requirements_missing():
    product = _product(preco=0, estoque=0, midia={"imagens": {"internas": [], "externas": []}})
    reasons, warnings = _validation_rules(product, None, None)
    assert any("Categoria Bling" in r for r in reasons)
    assert any("sem imagens" in r for r in reasons)
    assert any("sem preço" in r for r in reasons)
    assert any("sem estoque" in r for r in reasons)
    assert warnings == []


def test_validation_rules_require_mandatory_shopee_attributes():
    product = _product(marca="", variacoes=[])
    mapping = {"shopee_category_id": 100630}
    attr_rule = {
        "attributes": [
            {"name": "Brand", "display_name": "Marca", "mandatory": True},
            {"name": "Color", "display_name": "Cor", "mandatory": True},
        ]
    }
    reasons, _ = _validation_rules(product, mapping, attr_rule)
    assert any("Atributos obrigatórios" in r for r in reasons)
