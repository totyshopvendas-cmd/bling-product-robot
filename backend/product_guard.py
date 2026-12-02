"""Validação determinística antes do cadastro em JohnDrop/Dropper.

Este módulo não chama Bling nem fornecedor. Ele somente verifica o rascunho
montado pelo robô antes de preencher ou submeter o formulário.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

MAX_TITLE_LEN = 60
_ALLOWED_TITLE = re.compile(r"^[\w\s\-áéíóúâêîôûãõàèìòùçÁÉÍÓÚÂÊÎÔÛÃÕÀÈÌÒÙÇ]+$", re.UNICODE)


def validate_product_draft(
    *,
    raw_title: str,
    cleaned_title: str,
    sku: str,
    cost: float,
    sale_price: Optional[int],
    price_found: bool,
) -> Dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    title = (cleaned_title or "").strip()
    code = (sku or "").strip()

    if not (raw_title or "").strip():
        errors.append("título original vazio")
    if not title:
        errors.append("título final vazio")
    if len(title) > MAX_TITLE_LEN:
        errors.append(f"título acima de {MAX_TITLE_LEN} caracteres")
    if title and not _ALLOWED_TITLE.fullmatch(title):
        errors.append("título contém caracteres não permitidos")
    if not code:
        errors.append("SKU/código do produto ausente")
    elif title and not title.casefold().endswith(code.casefold()):
        errors.append("SKU/código não está no final do título")
    if cost is None or float(cost or 0) <= 0:
        errors.append("custo inválido")
    if not price_found or sale_price is None or int(sale_price or 0) <= 0:
        errors.append("preço de venda não encontrado na tabela")

    if title and len(title) >= 55:
        warnings.append("título próximo do limite de 60 caracteres")
    if not (sku or "").strip():
        warnings.append("o fornecedor pode exigir identificação manual")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "title": title,
        "title_length": len(title),
        "sku": code,
        "cost": float(cost or 0),
        "sale_price": int(sale_price or 0) if sale_price is not None else None,
    }


def format_validation(result: Dict[str, Any]) -> str:
    if result.get("ok"):
        suffix = f"; avisos: {', '.join(result['warnings'])}" if result.get("warnings") else ""
        return f"OK — título={result.get('title_length', 0)}/60; SKU={result.get('sku')}{suffix}"
    return "BLOQUEADO — " + "; ".join(result.get("errors") or ["dados inválidos"])
