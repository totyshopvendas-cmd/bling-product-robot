"""Bling uses more than one parent-reference shape for variation children."""


def is_variation_child(product: dict | None) -> bool:
    product = product or {}
    return bool(product.get("idProdutoPai") or
                (product.get("produtoPai") or {}).get("id") or
                ((product.get("variacao") or {}).get("produtoPai") or {}).get("id"))