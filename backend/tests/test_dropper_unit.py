import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from dropper_bot import _normalize_product


def test_dropper_structured_options_obey_conforme_estoque_block():
    raw = (
        "Produto Teste R$ 10,00 50 em estoque "
        "Esse anúncio sai com 2 variações inclusas: ROSA — SKU ProdDP1 10 un AZUL — SKU ProdDP2 40 un "
        "As cores serão enviadas conforme disponibilidade do estoque, sem opção de escolha."
    )
    product = _normalize_product({
        "title": "Produto Teste",
        "sku": "ProdDP9999",
        "description": raw,
        "price": "10,00",
        "stock": 50,
    }, "https://dropper.dropping.com.br/cliente/produtos/teste")
    assert product["variations"] == []
    assert product["variation_quantities"] == {}