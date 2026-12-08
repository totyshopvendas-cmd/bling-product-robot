"""Write-free tests for the isolated Bling -> Shopee sync foundation."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import shopee_bling_sync as sync


def test_snapshot_preserves_bling_fields_and_variations_without_writing():
    product = {
        "id": 123,
        "codigo": "SKU-123",
        "nome": "Produto completo",
        "descricao": "Descrição do Bling",
        "preco": 79.9,
        "estoque": 4,
        "ncm": "1234.56.78",
        "gtin": "7890000000000",
        "marca": "Marca X",
        "unidade": "UN",
        "peso": 0.8,
        "largura": 10,
        "altura": 20,
        "profundidade": 5,
        "categoria": {"id": 77},
        "midia": {"imagens": {"internas": [{"link": "https://cdn/img.jpg"}]}},
        "variacoes": [{
            "codigo": "SKU-123-A",
            "nome": "Azul",
            "estoque": 2,
            "preco": 81,
            "variacao": {"nome": "Cor: Azul"},
        }],
    }
    snapshot = sync.build_snapshot(product)
    assert snapshot["sku"] == "SKU-123"
    assert snapshot["description"] == "Descrição do Bling"
    assert snapshot["ncm"] == "1234.56.78"
    assert snapshot["variations"][0]["sku"] == "SKU-123-A"
    assert snapshot["images"] == ["https://cdn/img.jpg"]
    assert len(snapshot["fingerprint"]) == 64
    assert sync.SYNC_ENABLED is False


def test_diff_only_reports_changed_fields():
    current = sync.build_snapshot({"codigo": "SKU-1", "nome": "Novo", "preco": 10})
    previous = dict(current, name="Antigo")
    diff = sync.diff_snapshots(previous, current)
    assert diff["changed"] is True
    assert set(diff["fields"]) == {"name"}
