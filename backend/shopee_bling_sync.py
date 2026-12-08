"""Isolated Bling -> Shopee synchronization foundation.

This module is deliberately not imported by the existing robots. It builds a
canonical snapshot from a completed Bling product and computes changes without
sending anything to Shopee. The write path stays disabled until the shop OAuth
credentials and a test SKU are authorized.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

SYNC_ENABLED = False


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any, default: float = 0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _images(product: dict) -> List[str]:
    raw = (((product or {}).get("midia") or {}).get("imagens") or {}).get("internas") or []
    return [
        _text(item.get("link"))
        for item in raw
        if isinstance(item, dict) and _text(item.get("link"))
    ]


def _variation_snapshot(variation: dict) -> dict:
    return {
        "sku": _text(variation.get("codigo")),
        "name": _text(variation.get("nome")),
        "stock": int(_number(variation.get("estoque"), 0)),
        "price": _number(variation.get("preco") or variation.get("precoVenda")),
        "attributes": variation.get("variacao") or {},
    }


def build_snapshot(product: dict) -> dict:
    """Convert a complete Bling product into a stable, write-free snapshot."""
    variations = product.get("variacoes") or []
    snapshot = {
        "source": "bling",
        "product_id": product.get("id"),
        "sku": _text(product.get("codigo")),
        "name": _text(product.get("nome")),
        "description": _text(product.get("descricao")),
        "price": _number(product.get("preco") or product.get("precoVenda")),
        "stock": int(_number(product.get("estoque"), 0)),
        "ncm": _text(product.get("ncm")),
        "gtin": _text(product.get("gtin")),
        "brand": _text(product.get("marca")),
        "unit": _text(product.get("unidade")),
        "weight": _number(product.get("peso")),
        "width": _number(product.get("largura")),
        "height": _number(product.get("altura")),
        "length": _number(product.get("profundidade") or product.get("comprimento")),
        "category_id": product.get("categoria", {}).get("id") if isinstance(product.get("categoria"), dict) else product.get("categoria"),
        "images": _images(product),
        "variations": [_variation_snapshot(item) for item in variations if isinstance(item, dict)],
    }
    snapshot["fingerprint"] = snapshot_fingerprint(snapshot)
    return snapshot


def snapshot_fingerprint(snapshot: dict) -> str:
    body = {key: value for key, value in snapshot.items() if key != "fingerprint"}
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def diff_snapshots(previous: dict | None, current: dict) -> dict:
    """Return changed fields; this is the only input to the future write adapter."""
    previous = previous or {}
    fields = (
        "name", "description", "price", "stock", "ncm", "gtin", "brand",
        "unit", "weight", "width", "height", "length", "category_id",
        "images", "variations",
    )
    changed = {
        field: {"before": previous.get(field), "after": current.get(field)}
        for field in fields
        if previous.get(field) != current.get(field)
    }
    return {
        "sku": current.get("sku"),
        "changed": bool(changed),
        "fields": changed,
        "fingerprint": current.get("fingerprint") or snapshot_fingerprint(current),
    }
