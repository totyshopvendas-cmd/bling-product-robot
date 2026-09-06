"""Bling: fornecedor (JONH VARIEDADES) + vínculo multiloja por produto.

Passo pós-enriquecimento (individual e em lote):
  1. Aba Fornecedor → fornecedor JONH VARIEDADES com código = ID JohnDrop.
  2. Carrinho verde → Loja Virtual, Amazon, Kwai e Shopee: ID do fornecedor =
     ID JohnDrop e todas as categorias da loja marcadas.
Tudo idempotente: só cria/atualiza quando o estado no Bling difere.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

import bling_service
from robot_service import add_log

SUPPLIER_NAME_WORDS = ("JONH", "VARIEDADES")
TARGET_STORE_TYPES: Dict[str, str] = {
    "BlingLojaVirtual": "Loja Virtual",
    "Amazon": "Amazon",
    "Kwai": "Kwai",
    "Shopee": "Shopee",
}
_CACHE_TTL = 1800
_cache: dict = {"supplier": None, "stores": (0, []), "store_cats": {}}


def _fresh(ts: float) -> bool:
    return time.time() - ts < _CACHE_TTL


async def _get_json(path: str, params: dict) -> list:
    out: List[dict] = []
    pagina = 1
    while pagina < 50:
        r = await bling_service.bling_request("GET", path, params={**params, "pagina": pagina, "limite": 100})
        if r.status_code >= 400:
            raise RuntimeError(f"GET {path}: HTTP {r.status_code} — {r.text[:160]}")
        items = (r.json() or {}).get("data") or []
        out.extend(items)
        if len(items) < 100:
            break
        pagina += 1
    return out


async def get_supplier_id() -> Optional[int]:
    if _cache["supplier"]:
        return _cache["supplier"]
    r = await bling_service.bling_request("GET", "/contatos", params={"pesquisa": "JONH", "limite": 20})
    if r.status_code >= 400:
        return None
    for it in (r.json() or {}).get("data") or []:
        nome = (it.get("nome") or "").upper()
        if all(w in nome for w in SUPPLIER_NAME_WORDS):
            _cache["supplier"] = it.get("id")
            return _cache["supplier"]
    return None


async def get_target_stores() -> List[dict]:
    """Lojas ativas do tipo alvo: [{id, name, tipo}]."""
    ts, stores = _cache["stores"]
    if stores and _fresh(ts):
        return stores
    canais = await _get_json("/canais-venda", {})
    stores = [
        {"id": c["id"], "tipo": c["tipo"], "name": TARGET_STORE_TYPES[c["tipo"]]}
        for c in canais
        if c.get("tipo") in TARGET_STORE_TYPES and c.get("situacao") == 1
    ]
    _cache["stores"] = (time.time(), stores)
    return stores


async def get_store_category_ids(loja_id: int) -> List[int]:
    cached = _cache["store_cats"].get(loja_id)
    if cached and _fresh(cached[0]):
        return cached[1]
    items = await _get_json("/categorias/lojas", {"idLoja": loja_id})
    ids = sorted({it["id"] for it in items if (it.get("loja") or {}).get("id") == loja_id and it.get("id")})
    _cache["store_cats"][loja_id] = (time.time(), ids)
    return ids


async def ensure_supplier(product_id: int, product_name: str, johndrop_id: Optional[str],
                          cost: Optional[float]) -> str:
    """Garante vínculo JONH VARIEDADES com codigo = ID JohnDrop. Retorna created|updated|ok|no_supplier."""
    supplier_id = await get_supplier_id()
    if not supplier_id:
        return "no_supplier"
    r = await bling_service.bling_request("GET", "/produtos/fornecedores", params={"idProduto": product_id, "limite": 100})
    links = (r.json() or {}).get("data") or [] if r.status_code < 400 else []
    existing = next((l for l in links if (l.get("fornecedor") or {}).get("id") == supplier_id), None)

    body: dict = {
        "produto": {"id": product_id},
        "fornecedor": {"id": supplier_id},
        "descricao": (existing or {}).get("descricao") or (product_name or "")[:120],
        "padrao": True,
        "garantia": (existing or {}).get("garantia") or 0,
    }
    code = str(johndrop_id) if johndrop_id else ((existing or {}).get("codigo") or "")
    body["codigo"] = code
    cost_val = cost if cost and cost > 0 else (existing or {}).get("precoCusto")
    if cost_val:
        body["precoCusto"] = round(float(cost_val), 2)
        body["precoCompra"] = round(float((existing or {}).get("precoCompra") or cost_val), 2)

    if existing:
        if (existing.get("codigo") or "") == code and existing.get("padrao"):
            return "ok"
        r = await bling_service.bling_request("PUT", f"/produtos/fornecedores/{existing['id']}", json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"fornecedor PUT HTTP {r.status_code}: {r.text[:160]}")
        return "updated"
    r = await bling_service.bling_request("POST", "/produtos/fornecedores", json=body)
    if r.status_code >= 400:
        raise RuntimeError(f"fornecedor POST HTTP {r.status_code}: {r.text[:160]}")
    return "created"


def _store_link_differs(existing: dict, desired: dict) -> bool:
    if (existing.get("codigo") or "").strip() != desired["codigo"].strip():
        return True
    if ((existing.get("fornecedorLoja") or {}).get("id") or 0) != ((desired.get("fornecedorLoja") or {}).get("id") or 0):
        return True
    have = {c.get("id") for c in existing.get("categoriasProdutos") or []}
    want = {c["id"] for c in desired.get("categoriasProdutos") or []}
    return have != want


async def ensure_store_links(product_id: int, sku: str, preco: float,
                             johndrop_id: Optional[str]) -> Dict[str, str]:
    """Para cada loja alvo cria/atualiza o vínculo. Retorna {loja: created|updated|ok|error:...}."""
    stores = await get_target_stores()
    results: Dict[str, str] = {}
    if not stores:
        return results
    r = await bling_service.bling_request("GET", "/produtos/lojas", params={"idProduto": product_id, "limite": 100})
    existing_links = (r.json() or {}).get("data") or [] if r.status_code < 400 else []
    by_store = {(l.get("loja") or {}).get("id"): l for l in existing_links}

    for store in stores:
        name = store["name"]
        try:
            if name == "Shopee":
                import shopee_guard

                guard = await shopee_guard.validate_product_for_export_guard(product_id)
                if guard.get("status") != "APPROVED":
                    reason = "; ".join((guard.get("blocking_reasons") or ["reprovado"])[:2])
                    results[name] = f"blocked: {reason}"
                    continue
            cats = await get_store_category_ids(store["id"])
            existing = by_store.get(store["id"])
            # "ID na loja" NÃO deve ser preenchido pelo robô. Bling exige a chave; " " grava vazio.
            # Se o valor atual foi o SKU (gravado por versão anterior) ou está vazio → limpa;
            # qualquer outro valor (definido manualmente) é preservado.
            cur_code = ((existing or {}).get("codigo") or "").strip()
            keep_code = cur_code if cur_code and cur_code.upper() != (sku or "").upper() else " "
            desired: dict = {
                "codigo": keep_code,
                "preco": (existing or {}).get("preco") or preco or 0,
                "precoPromocional": (existing or {}).get("precoPromocional") or 0,
                "produto": {"id": product_id},
                "loja": {"id": store["id"]},
                "categoriasProdutos": [{"id": c} for c in cats],
            }
            if johndrop_id and str(johndrop_id).isdigit():
                desired["fornecedorLoja"] = {"id": int(johndrop_id)}
            elif existing and (existing.get("fornecedorLoja") or {}).get("id"):
                desired["fornecedorLoja"] = existing["fornecedorLoja"]
            if existing:
                if not _store_link_differs(existing, desired):
                    results[name] = "ok"
                    continue
                r = await bling_service.bling_request("PUT", f"/produtos/lojas/{existing['id']}", json=desired)
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")
                results[name] = "updated"
            else:
                r = await bling_service.bling_request("POST", "/produtos/lojas", json=desired)
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")
                results[name] = "created"
        except Exception as e:
            results[name] = f"error: {str(e)[:120]}"
    return results


async def get_product_status(product_id: int) -> dict:
    """Estado atual do produto no Bling para fornecedor + multiloja."""
    supplier_id = await get_supplier_id()
    r = await bling_service.bling_request(
        "GET", "/produtos/fornecedores", params={"idProduto": product_id, "limite": 100},
    )
    links = (r.json() or {}).get("data") or [] if r.status_code < 400 else []
    sup = next((l for l in links if (l.get("fornecedor") or {}).get("id") == supplier_id), None)

    r = await bling_service.bling_request(
        "GET", "/produtos/lojas", params={"idProduto": product_id, "limite": 100},
    )
    store_links = (r.json() or {}).get("data") or [] if r.status_code < 400 else []
    stores = await get_target_stores()
    by_store = {(l.get("loja") or {}).get("id"): l for l in store_links}
    return {
        "product_id": product_id,
        "supplier": {"linked": bool(sup), "codigo": (sup or {}).get("codigo")} if supplier_id else None,
        "stores": [
            {
                "name": s["name"],
                "loja_id": s["id"],
                "linked": s["id"] in by_store,
                "fornecedor_loja_id": ((by_store.get(s["id"]) or {}).get("fornecedorLoja") or {}).get("id"),
                "categorias": len((by_store.get(s["id"]) or {}).get("categoriasProdutos") or []),
            }
            for s in stores
        ],
    }


def is_status_complete(status: dict, johndrop_id: Optional[str] = None) -> bool:
    """Produto está completo quando fornecedor + 4 lojas alvo estão corretos."""
    supplier = status.get("supplier") or {}
    if not supplier.get("linked"):
        return False
    jd_int = int(johndrop_id) if johndrop_id and str(johndrop_id).isdigit() else None
    stores = status.get("stores") or []
    if not stores:
        return False
    for store in stores:
        if not store.get("linked"):
            return False
        if int(store.get("categorias") or 0) <= 0:
            return False
        fornecedor_loja_id = store.get("fornecedor_loja_id")
        if jd_int is not None and fornecedor_loja_id != jd_int:
            return False
        if jd_int is None and not fornecedor_loja_id:
            return False
    return True


async def apply(product_id: int, sku: str, product: dict, johndrop_id: Optional[str],
                cost: Optional[float] = None) -> dict:
    """Executa fornecedor + multiloja para um produto. Nunca levanta exceção."""
    out: dict = {"johndrop_id": johndrop_id, "supplier": None, "stores": {}}
    name = product.get("nome") or ""
    preco = product.get("preco") or 0
    try:
        out["supplier"] = await ensure_supplier(product_id, name, johndrop_id, cost)
    except Exception as e:
        out["supplier"] = f"error: {str(e)[:120]}"
    try:
        out["stores"] = await ensure_store_links(product_id, sku, preco, johndrop_id)
    except Exception as e:
        out["stores"] = {"_": f"error: {str(e)[:120]}"}

    errors = [v for v in [out["supplier"], *out["stores"].values()] if str(v).startswith("error")]
    changed = [k for k, v in out["stores"].items() if v in ("created", "updated")]
    level = "warning" if errors or not johndrop_id else "success"
    msg = (
        f"Fornecedor/Multiloja {sku}: fornecedor={out['supplier']}, "
        f"lojas={', '.join(f'{k}={v}' for k, v in out['stores'].items()) or 'nenhuma'}"
    )
    if not johndrop_id:
        msg += " — ID JohnDrop não encontrado (atualize 'IDs JohnDrop' e rode novamente)"
    await add_log(level, msg)
    out["ok"] = not errors
    out["changed"] = changed
    return out
