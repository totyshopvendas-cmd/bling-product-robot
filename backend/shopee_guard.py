"""Shopee category sync + export guard.

Objetivos:
1. Conectar a loja Shopee via OAuth da Open Platform.
2. Sincronizar árvore de categorias da Shopee e criar vínculos de categoria no Bling.
3. Validar se um produto pode ser exportado para a Shopee.
4. Bloquear automaticamente produtos reprovados removendo o vínculo de loja Shopee no Bling.

O módulo é deliberadamente conservador: se faltar mapeamento de categoria,
imagem, preço, estoque ou dimensões mínimas, o produto é marcado como BLOCKED.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

import bling_service
from db import db
from robot_service import add_log
from social_service import _dec, _enc


router = APIRouter(prefix="/shopee", tags=["shopee"])

APP_BASE_URL = (os.environ.get("APP_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")

SHOPEE_API_BASE_URL = os.environ.get("SHOPEE_API_BASE_URL", "https://openplatform.shopee.com.br").rstrip("/")
SHOPEE_REDIRECT_URI = f"{APP_BASE_URL}/api/shopee/callback"
AUTO_APPLY_MIN_CONFIDENCE = 0.58

_TOKEN_REFRESH_LOCK = asyncio.Lock()
_CATEGORY_SYNC_STATE: dict[str, Any] = {
    "running": False,
    "phase": "idle",
    "processed": 0,
    "total": 0,
    "current": None,
    "last_run": None,
    "task": None,
}
_VALIDATION_STATE: dict[str, Any] = {
    "running": False,
    "processed": 0,
    "total": 0,
    "current": None,
    "last_run": None,
    "task": None,
}

_PROHIBITED_PATTERNS = [
    (re.compile(r"\b(armas?|pistolas?|revólver|revolver|munições?|munição)\b", re.I), "Item com palavra-chave de arma/produto restrito."),
    (re.compile(r"\b(cigarros?|tabaco|vape|pod descartável)\b", re.I), "Produto potencialmente proibido pela Shopee."),
    (re.compile(r"\b(medicamentos?|remédios?|anabolizantes?)\b", re.I), "Medicamentos exigem revisão manual e costumam ser restritos."),
    (re.compile(r"\b(fogos de artifício|explosivos?)\b", re.I), "Fogos/explosivos exigem bloqueio preventivo."),
]


class ShopeeCredentialsPayload(BaseModel):
    partner_id: str
    partner_key: str


class ShopeeActionPayload(BaseModel):
    apply_to_bling: bool = True
    limit: int = 1000


class ManualMappingPayload(BaseModel):
    bling_category_id: int
    shopee_category_id: int
    apply_to_bling: bool = True


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_text(value: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())


def _norm_tokens(value: str) -> set[str]:
    value = re.sub(r"[^\w\s]", " ", value.lower())
    stop = {"de", "da", "do", "para", "com", "sem", "em", "e", "a", "o"}
    return {t for t in value.split() if len(t) > 2 and t not in stop}


def _count_images(product: dict) -> int:
    imgs = (product.get("midia") or {}).get("imagens") or {}
    return len(imgs.get("internas") or []) + len(imgs.get("externas") or [])


def _price_of(product: dict) -> float:
    try:
        return float(product.get("preco") or 0)
    except Exception:
        return 0.0


def _stock_of(product: dict) -> int:
    try:
        return int(product.get("estoque") or 0)
    except Exception:
        return 0


def _dimensions_of(product: dict) -> dict[str, float]:
    keys = {
        "peso": ["pesoLiquido", "pesoBruto"],
        "altura": ["alturaProduto", "alturaEmbalagem"],
        "largura": ["larguraProduto", "larguraEmbalagem"],
        "comprimento": ["profundidadeProduto", "comprimentoProduto", "profundidadeEmbalagem", "comprimentoEmbalagem"],
    }
    out: dict[str, float] = {"peso": 0.0, "altura": 0.0, "largura": 0.0, "comprimento": 0.0}
    for label, options in keys.items():
        for opt in options:
            val = product.get(opt)
            try:
                num = float(val or 0)
            except Exception:
                num = 0.0
            if num > 0:
                out[label] = num
                break
    return out


def _first_variation_hint(product: dict) -> str:
    for child in product.get("variacoes") or []:
        name = _clean_text(((child.get("variacao") or {}).get("nome") or ""))
        if ":" in name:
            return name.split(":", 1)[-1].strip()
        if name:
            return name
    return ""


def _public_state(state: dict) -> dict:
    return {k: v for k, v in state.items() if k != "task"}


async def _config_doc() -> Optional[dict]:
    return await db.integration_credentials.find_one({"provider": "shopee"})


def _mask_partner_id(partner_id: Optional[str]) -> Optional[str]:
    if not partner_id:
        return None
    partner_id = str(partner_id)
    return partner_id if len(partner_id) <= 4 else f"{partner_id[:3]}***{partner_id[-2:]}"


def _sign(partner_id: str, partner_key: str, path: str, timestamp: int,
          access_token: Optional[str] = None, shop_id: Optional[str] = None) -> str:
    base = f"{partner_id}{path}{timestamp}"
    if access_token and shop_id:
        base = f"{base}{access_token}{shop_id}"
    return hmac.new(partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()


async def _request(
    method: str,
    path: str,
    *,
    params: Optional[dict] = None,
    json_body: Optional[dict] = None,
    with_auth: bool = True,
) -> dict:
    doc = await _config_doc()
    if not doc:
        raise HTTPException(400, "Shopee não configurada")
    partner_id = str(doc.get("partner_id") or "").strip()
    partner_key = _dec(doc.get("partner_key_enc"))
    if not partner_id or not partner_key:
        raise HTTPException(400, "Credenciais Shopee incompletas")
    access_token = None
    shop_id = None
    if with_auth:
        tokens = await ensure_tokens()
        access_token = tokens["access_token"]
        shop_id = str(tokens["shop_id"])
    timestamp = int(_now().timestamp())
    query = {**(params or {}), "partner_id": int(partner_id), "timestamp": timestamp}
    query["sign"] = _sign(partner_id, partner_key, path, timestamp, access_token, shop_id)
    if with_auth:
        query["access_token"] = access_token
        query["shop_id"] = int(shop_id)

    async with httpx.AsyncClient(timeout=40.0) as client:
        response = await client.request(
            method,
            f"{SHOPEE_API_BASE_URL}{path}",
            params=query,
            json=json_body,
            headers={"Content-Type": "application/json"},
        )
    if response.status_code >= 400:
        raise HTTPException(response.status_code, f"Shopee HTTP {response.status_code}: {response.text[:300]}")
    body = response.json()
    if body.get("error"):
        raise HTTPException(400, body.get("message") or body.get("error"))
    return body.get("response") or {}


async def ensure_tokens() -> dict:
    doc = await _config_doc()
    if not doc or not doc.get("shop_id"):
        raise HTTPException(400, "Loja Shopee ainda não conectada")
    access_token = _dec(doc.get("access_token_enc"))
    refresh_token = _dec(doc.get("refresh_token_enc"))
    expires_at_raw = doc.get("access_token_expires_at")
    expires_at = datetime.fromisoformat(expires_at_raw) if expires_at_raw else _now() - timedelta(minutes=1)
    if access_token and expires_at > _now() + timedelta(seconds=90):
        return {"access_token": access_token, "shop_id": doc["shop_id"]}

    async with _TOKEN_REFRESH_LOCK:
        doc = await _config_doc()
        access_token = _dec(doc.get("access_token_enc")) if doc else None
        refresh_token = _dec(doc.get("refresh_token_enc")) if doc else None
        expires_at_raw = doc.get("access_token_expires_at") if doc else None
        expires_at = datetime.fromisoformat(expires_at_raw) if expires_at_raw else _now() - timedelta(minutes=1)
        if access_token and expires_at > _now() + timedelta(seconds=90):
            return {"access_token": access_token, "shop_id": doc["shop_id"]}
        if not refresh_token:
            raise HTTPException(400, "Refresh token Shopee ausente")

        partner_id = str(doc.get("partner_id") or "")
        partner_key = _dec(doc.get("partner_key_enc"))
        shop_id = str(doc.get("shop_id") or "")
        path = "/api/v2/auth/access_token/get"
        timestamp = int(_now().timestamp())
        sign = _sign(partner_id, partner_key, path, timestamp)
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{SHOPEE_API_BASE_URL}{path}",
                params={"partner_id": int(partner_id), "timestamp": timestamp, "sign": sign},
                json={"refresh_token": refresh_token, "partner_id": int(partner_id), "shop_id": int(shop_id)},
                headers={"Content-Type": "application/json"},
            )
        if response.status_code >= 400:
            raise HTTPException(response.status_code, f"Shopee refresh falhou: {response.text[:300]}")
        body = response.json()
        if body.get("error"):
            raise HTTPException(400, body.get("message") or body.get("error"))
        payload = body.get("response") or {}
        new_access = payload.get("access_token")
        new_refresh = payload.get("refresh_token") or refresh_token
        expires_at = _now() + timedelta(seconds=int(payload.get("expire_in") or 14400))
        await db.integration_credentials.update_one(
            {"provider": "shopee"},
            {"$set": {
                "access_token_enc": _enc(new_access),
                "refresh_token_enc": _enc(new_refresh),
                "access_token_expires_at": expires_at.isoformat(),
                "updated_at": _now().isoformat(),
            }},
        )
        return {"access_token": new_access, "shop_id": int(shop_id)}


async def _fetch_bling_categories() -> list[dict]:
    out: list[dict] = []
    pagina = 1
    while pagina < 50:
        r = await bling_service.bling_request(
            "GET", "/categorias/produtos", params={"pagina": pagina, "limite": 100},
        )
        if r.status_code >= 400:
            break
        items = (r.json() or {}).get("data") or []
        if not items:
            break
        out.extend({
            "id": item.get("id"),
            "descricao": item.get("descricao") or "",
            "pai_id": (item.get("categoriaPai") or {}).get("id"),
        } for item in items if item.get("id"))
        if len(items) < 100:
            break
        pagina += 1
    return out


def _flatten_categories(nodes: list[dict], trail: Optional[list[str]] = None) -> list[dict]:
    """Aceita árvore aninhada (children) ou lista plana (parent_category_id) da Shopee."""
    trail = trail or []
    flat: list[dict] = []
    for node in nodes or []:
        name = _clean_text(node.get("display_category_name") or node.get("category_name") or node.get("original_category_name") or "")
        path = trail + ([name] if name else [])
        children = node.get("children") or []
        has_children = bool(node.get("has_children") or children)
        flat.append({
            "category_id": int(node.get("category_id") or 0),
            "parent_category_id": int(node.get("parent_category_id") or 0),
            "name": name,
            "path": " > ".join([p for p in path if p]),
            "has_children": has_children,
            "is_leaf": not has_children,
        })
        if children:
            for child in children:
                child.setdefault("parent_category_id", node.get("category_id"))
            flat.extend(_flatten_categories(children, path))
    flat = [f for f in flat if f.get("category_id")]
    if trail:
        return flat
    by_id = {f["category_id"]: f for f in flat}
    parents = {f["parent_category_id"] for f in flat if f["parent_category_id"]}
    for item in flat:
        if item["category_id"] in parents:
            item["has_children"] = True
            item["is_leaf"] = False
        names, cur, seen = [], item, set()
        while cur and cur["category_id"] not in seen:
            seen.add(cur["category_id"])
            names.append(cur["name"])
            cur = by_id.get(cur["parent_category_id"])
        item["path"] = " > ".join([n for n in reversed(names) if n])
    return flat


def _score_mapping(bling_name: str, shopee_name: str, shopee_path: str) -> float:
    a = _norm_tokens(bling_name)
    b = _norm_tokens(f"{shopee_name} {shopee_path}")
    if not a or not b:
        return 0.0
    overlap = len(a & b) / max(len(a | b), 1)
    exact = 0.35 if _clean_text(bling_name).lower() == _clean_text(shopee_name).lower() else 0.0
    contains = 0.15 if _clean_text(bling_name).lower() in shopee_path.lower() else 0.0
    return round(min(0.99, overlap + exact + contains), 4)


async def _get_shopee_store_id() -> Optional[int]:
    import bling_multistore

    stores = await bling_multistore.get_target_stores()
    for store in stores:
        if store.get("tipo") == "Shopee" or (store.get("name") or "").lower() == "shopee":
            return int(store["id"])
    return None


async def _fetch_existing_store_category_links(loja_id: int) -> dict[int, dict]:
    pagina = 1
    out: dict[int, dict] = {}
    while pagina < 50:
        r = await bling_service.bling_request(
            "GET", "/categorias/lojas", params={"pagina": pagina, "limite": 100, "idLoja": loja_id},
        )
        if r.status_code >= 400:
            break
        items = (r.json() or {}).get("data") or []
        if not items:
            break
        for item in items:
            cat_id = (item.get("categoriaProduto") or {}).get("id")
            if cat_id:
                out[int(cat_id)] = item
        if len(items) < 100:
            break
        pagina += 1
    return out


async def _sync_attribute_tree(shop_id: int, category_id: int) -> dict:
    existing = await db.shopee_attribute_rules.find_one(
        {"shop_id": shop_id, "category_id": category_id}, {"_id": 0},
    )
    if existing:
        return existing
    resp = await _request(
        "GET",
        "/api/v2/product/get_attribute_tree",
        params={"category_id_list": [category_id], "language": "pt-br"},
        with_auth=True,
    )
    entry = next((x for x in resp.get("list") or [] if int(x.get("category_id") or 0) == int(category_id)), None)
    raw_attrs = (entry or {}).get("attribute_tree") or resp.get("attribute_list") or []
    attributes = []
    for attr in raw_attrs:
        info = attr.get("attribute_info") or {}
        attributes.append({
            "attribute_id": attr.get("attribute_id"),
            "name": _clean_text(info.get("original_attribute_name") or attr.get("original_attribute_name") or ""),
            "display_name": _clean_text(info.get("display_attribute_name") or attr.get("display_attribute_name") or ""),
            "mandatory": bool(attr.get("mandatory") or attr.get("is_mandatory")),
            "input_type": info.get("input_type") or attr.get("input_type"),
        })
    rule = {
        "shop_id": shop_id,
        "category_id": category_id,
        "attributes": attributes,
        "synced_at": _now().isoformat(),
    }
    await db.shopee_attribute_rules.update_one(
        {"shop_id": shop_id, "category_id": category_id},
        {"$set": rule},
        upsert=True,
    )
    return rule


def _attribute_has_value(product: dict, attr_name: str) -> bool:
    name = attr_name.lower()
    brand = _clean_text(product.get("marca") or "")
    dims = _dimensions_of(product)
    color = _first_variation_hint(product)
    checks = [
        (("marca", "brand"), bool(brand)),
        (("fabricante", "manufacturer"), bool(brand)),
        (("modelo", "model"), bool(_clean_text(product.get("codigo") or ""))),
        (("cor", "color"), bool(color)),
        (("peso", "weight"), dims["peso"] > 0),
        (("altura", "height"), dims["altura"] > 0),
        (("largura", "width"), dims["largura"] > 0),
        (("comprimento", "length"), dims["comprimento"] > 0),
    ]
    for keywords, ok in checks:
        if any(k in name for k in keywords):
            return ok
    if "voltag" in name or "voltage" in name:
        text = f"{product.get('nome') or ''} {product.get('descricaoCurta') or ''} {product.get('descricaoComplementar') or ''}"
        return bool(re.search(r"\b(110|127|220|bivolt|5v|12v|24v)\b", text, re.I))
    return False


def _validation_rules(product: dict, mapping: Optional[dict], attribute_rule: Optional[dict]) -> tuple[list[str], list[str]]:
    reasons: list[str] = []
    warnings: list[str] = []
    if not mapping:
        reasons.append("Categoria Bling ainda não foi vinculada a uma categoria Shopee.")
    if _count_images(product) <= 0:
        reasons.append("Produto sem imagens no Bling.")
    if _price_of(product) <= 0:
        reasons.append("Produto sem preço válido.")
    if _stock_of(product) <= 0:
        reasons.append("Produto sem estoque disponível.")
    dims = _dimensions_of(product)
    for label, value in dims.items():
        if value <= 0:
            reasons.append(f"Produto sem {label} configurado(a) no Bling.")
    text = f"{product.get('nome') or ''} {product.get('descricaoCurta') or ''}"
    for pattern, message in _PROHIBITED_PATTERNS:
        if pattern.search(text) and message not in reasons:
            reasons.append(message)
    if mapping and mapping.get("shopee_is_leaf") is False:
        reasons.append("Categoria Shopee vinculada não é uma categoria final (folha).")
    if attribute_rule:
        missing_attrs = []
        for attr in attribute_rule.get("attributes") or []:
            name = _clean_text(attr.get("name") or attr.get("original_attribute_name") or attr.get("display_attribute_name") or "")
            mandatory = bool(attr.get("mandatory") or attr.get("is_mandatory"))
            if not mandatory or not name:
                continue
            if not _attribute_has_value(product, name):
                missing_attrs.append(attr.get("display_name") or name)
        if missing_attrs:
            reasons.append("Atributos obrigatórios da Shopee sem valor: " + ", ".join(missing_attrs[:8]))
        if len(attribute_rule.get("attributes") or []) == 0:
            warnings.append("A Shopee não retornou atributos para esta categoria; revise manualmente.")
    return reasons, warnings


async def get_mapping_for_bling_category(bling_category_id: Optional[int]) -> Optional[dict]:
    if not bling_category_id:
        return None
    return await db.shopee_category_mappings.find_one(
        {"bling_category_id": int(bling_category_id)}, {"_id": 0},
    )


async def _fetch_bling_product_full(product_id: int) -> Optional[dict]:
    r = await bling_service.bling_request("GET", f"/produtos/{product_id}")
    if r.status_code >= 400:
        return None
    return (r.json() or {}).get("data") or None


async def _find_shopee_store_link(product_id: int) -> tuple[Optional[int], Optional[dict]]:
    loja_id = await _get_shopee_store_id()
    if not loja_id:
        return None, None
    r = await bling_service.bling_request("GET", "/produtos/lojas", params={"idProduto": product_id, "limite": 100})
    if r.status_code >= 400:
        return loja_id, None
    items = (r.json() or {}).get("data") or []
    link = next((item for item in items if ((item.get("loja") or {}).get("id") or 0) == loja_id), None)
    return loja_id, link


async def apply_blocking_to_product(product_id: int, blocked: bool) -> dict:
    loja_id, link = await _find_shopee_store_link(product_id)
    if not loja_id:
        return {"action": "no_shopee_store", "removed": False}
    if not blocked:
        return {"action": "allowed", "removed": False}
    if not link:
        return {"action": "already_without_link", "removed": False}
    link_id = link.get("id")
    if not link_id:
        return {"action": "link_without_id", "removed": False}
    r = await bling_service.bling_request("DELETE", f"/produtos/lojas/{link_id}")
    if r.status_code >= 400:
        return {"action": f"delete_failed_{r.status_code}", "removed": False}
    return {"action": "removed_shopee_link", "removed": True}


async def validate_product(product_id: int, apply_blocking: bool = True, source: str = "manual") -> dict:
    product = await _fetch_bling_product_full(product_id)
    if not product:
        raise HTTPException(404, "Produto Bling não encontrado")
    category_id = ((product.get("categoria") or {}).get("id") if product.get("categoria") else None)
    sku = _clean_text(product.get("codigo") or "")
    mapping = await get_mapping_for_bling_category(category_id)
    attribute_rule = None
    if mapping and mapping.get("shopee_category_id"):
        config = await _config_doc()
        if config and config.get("shop_id"):
            try:
                attribute_rule = await _sync_attribute_tree(int(config["shop_id"]), int(mapping["shopee_category_id"]))
            except Exception as exc:
                await add_log("warning", f"Shopee atributos {sku}: {exc}")
    reasons, warnings = _validation_rules(product, mapping, attribute_rule)
    status = "BLOCKED" if reasons else "APPROVED"
    action = {"action": "not_applied", "removed": False}
    if apply_blocking:
        action = await apply_blocking_to_product(product_id, status == "BLOCKED")
    report = {
        "product_id": product_id,
        "sku": sku,
        "name": product.get("nome") or "",
        "bling_category_id": category_id,
        "shopee_category_id": mapping.get("shopee_category_id") if mapping else None,
        "shopee_category_name": mapping.get("shopee_category_name") if mapping else None,
        "status": status,
        "blocking_reasons": reasons,
        "warnings": warnings,
        "validated_at": _now().isoformat(),
        "apply_blocking": apply_blocking,
        "action": action,
        "source": source,
    }
    await db.shopee_validation_reports.update_one(
        {"product_id": product_id},
        {"$set": report},
        upsert=True,
    )
    return report


async def validate_product_for_export_guard(product_id: int) -> dict:
    """Validação usada pelo fluxo automático do multiloja. Só atua com Shopee conectada e categorias sincronizadas."""
    config = await _config_doc()
    if not config or not config.get("shop_id"):
        return {"status": "APPROVED", "blocking_reasons": [], "warnings": ["Shopee não conectada."], "action": {"action": "not_configured"}}
    if await db.shopee_category_mappings.count_documents({"shop_id": int(config["shop_id"])}, limit=1) == 0:
        return {"status": "APPROVED", "blocking_reasons": [], "warnings": ["Categorias Shopee ainda não sincronizadas."], "action": {"action": "not_synced"}}
    return await validate_product(product_id, apply_blocking=True, source="automatic")


async def _apply_mapping_to_bling(bling_cat_id: int, leaf: dict, loja_id: int, existing_links: dict[int, dict]) -> dict:
    body = {
        "descricao": leaf.get("path") or leaf.get("name"),
        "codigo": str(leaf.get("category_id")),
        "loja": {"id": loja_id},
        "categoriaProduto": {"id": bling_cat_id},
    }
    existing = existing_links.get(int(bling_cat_id))
    if existing and (existing.get("codigo") or "") == body["codigo"]:
        return {"applied": True, "applied_status": "ok"}
    if existing and existing.get("id"):
        r = await bling_service.bling_request("PUT", f"/categorias/lojas/{existing['id']}", json=body)
    else:
        r = await bling_service.bling_request("POST", "/categorias/lojas", json=body)
    if r.status_code < 300:
        return {"applied": True, "applied_status": "updated" if existing else "created"}
    return {"applied": False, "applied_status": f"error_{r.status_code}", "last_error": r.text[:240]}


async def _run_category_sync(apply_to_bling: bool) -> None:
    _CATEGORY_SYNC_STATE.update({
        "running": True,
        "phase": "categories",
        "processed": 0,
        "total": 0,
        "current": None,
        "last_run": None,
    })
    started = _now().isoformat()
    run = {
        "run_id": started,
        "status": "running",
        "started_at": started,
        "phase": "categories",
        "apply_to_bling": apply_to_bling,
    }
    await db.shopee_category_sync_runs.insert_one(run)
    try:
        config = await _config_doc()
        if not config or not config.get("shop_id"):
            raise RuntimeError("Conecte a Shopee antes de sincronizar categorias")

        resp = await _request("GET", "/api/v2/product/get_category", params={"language": "pt_BR"})
        categories = _flatten_categories(resp.get("category_list") or [])
        shop_id = int(config["shop_id"])
        await db.shopee_categories.delete_many({"shop_id": shop_id})
        if categories:
            await db.shopee_categories.insert_many([
                {**item, "shop_id": shop_id, "synced_at": _now().isoformat()} for item in categories
            ])

        leaves = [c for c in categories if c.get("is_leaf")]
        bling_categories = await _fetch_bling_categories()
        shopee_loja_id = await _get_shopee_store_id()
        existing_links = await _fetch_existing_store_category_links(shopee_loja_id) if (apply_to_bling and shopee_loja_id) else {}

        _CATEGORY_SYNC_STATE["phase"] = "mappings"
        _CATEGORY_SYNC_STATE["total"] = len(bling_categories)
        await db.shopee_category_sync_runs.update_one(
            {"run_id": started},
            {"$set": {"phase": "mappings", "total": len(bling_categories), "shopee_leaf_categories": len(leaves)}},
        )

        applied = 0
        blocked = 0
        for idx, bling_cat in enumerate(bling_categories, start=1):
            _CATEGORY_SYNC_STATE["processed"] = idx
            _CATEGORY_SYNC_STATE["current"] = bling_cat.get("descricao") or str(bling_cat.get("id"))
            scored = sorted(
                [
                    {
                        **leaf,
                        "confidence": _score_mapping(bling_cat.get("descricao") or "", leaf.get("name") or "", leaf.get("path") or ""),
                    }
                    for leaf in leaves
                ],
                key=lambda item: item["confidence"],
                reverse=True,
            )
            best = scored[0] if scored else None
            confidence = float((best or {}).get("confidence") or 0.0)
            current = await db.shopee_category_mappings.find_one(
                {"shop_id": shop_id, "bling_category_id": bling_cat["id"]}, {"_id": 0},
            )
            if current and current.get("status") == "manual":
                if apply_to_bling and shopee_loja_id and current.get("shopee_category_id"):
                    res = await _apply_mapping_to_bling(
                        bling_cat["id"],
                        {"category_id": current["shopee_category_id"], "name": current.get("shopee_category_name"), "path": current.get("shopee_category_path")},
                        shopee_loja_id, existing_links,
                    )
                    await db.shopee_category_mappings.update_one(
                        {"shop_id": shop_id, "bling_category_id": bling_cat["id"]},
                        {"$set": {**res, "updated_at": _now().isoformat()}},
                    )
                    if res.get("applied"):
                        applied += 1
                continue

            mapping_doc = {
                "shop_id": shop_id,
                "bling_category_id": bling_cat["id"],
                "bling_category_name": bling_cat.get("descricao") or "",
                "shopee_category_id": (best or {}).get("category_id"),
                "shopee_category_name": (best or {}).get("name"),
                "shopee_category_path": (best or {}).get("path"),
                "shopee_is_leaf": bool((best or {}).get("is_leaf", True)),
                "confidence": confidence,
                "loja_id": shopee_loja_id,
                "status": "mapped" if confidence >= AUTO_APPLY_MIN_CONFIDENCE else "review",
                "updated_at": _now().isoformat(),
                "applied": False,
            }

            if apply_to_bling and shopee_loja_id and best and confidence >= AUTO_APPLY_MIN_CONFIDENCE:
                mapping_doc.update(await _apply_mapping_to_bling(bling_cat["id"], best, shopee_loja_id, existing_links))
                if mapping_doc.get("applied"):
                    applied += 1
            else:
                blocked += 1

            await db.shopee_category_mappings.update_one(
                {"shop_id": shop_id, "bling_category_id": bling_cat["id"]},
                {"$set": mapping_doc},
                upsert=True,
            )

        finished = _now().isoformat()
        _CATEGORY_SYNC_STATE.update({
            "running": False,
            "phase": "done",
            "last_run": {
                "status": "done",
                "started_at": started,
                "finished_at": finished,
                "total": len(bling_categories),
                "processed": len(bling_categories),
                "applied": applied,
                "review": blocked,
                "leaf_categories": len(leaves),
            },
        })
        await db.shopee_category_sync_runs.update_one(
            {"run_id": started},
            {"$set": {
                "status": "done",
                "finished_at": finished,
                "total": len(bling_categories),
                "processed": len(bling_categories),
                "applied": applied,
                "review": blocked,
                "leaf_categories": len(leaves),
            }},
        )
        await add_log("success", f"Shopee categorias: {applied} vínculos aplicados no Bling; {blocked} para revisão")
    except Exception as exc:
        finished = _now().isoformat()
        _CATEGORY_SYNC_STATE.update({
            "running": False,
            "phase": "error",
            "last_run": {"status": "error", "started_at": started, "finished_at": finished, "error": str(exc)[:240]},
        })
        await db.shopee_category_sync_runs.update_one(
            {"run_id": started},
            {"$set": {"status": "error", "finished_at": finished, "error": str(exc)[:240]}},
        )
        await add_log("error", f"Shopee categorias falhou: {exc}")
        raise


async def _run_validation(limit: int, apply_blocking: bool = True) -> None:
    _VALIDATION_STATE.update({"running": True, "processed": 0, "total": 0, "current": None, "last_run": None, "apply_blocking": apply_blocking})
    started = _now().isoformat()
    await db.shopee_validation_runs.insert_one({"run_id": started, "status": "running", "started_at": started, "limit": limit, "apply_blocking": apply_blocking})
    try:
        page = 1
        product_ids: list[int] = []
        while page < 80 and len(product_ids) < limit:
            r = await bling_service.bling_request("GET", "/produtos", params={"pagina": page, "limite": 100, "criterio": 2})
            if r.status_code >= 400:
                break
            items = (r.json() or {}).get("data") or []
            if not items:
                break
            for item in items:
                if item.get("id") and not item.get("idProdutoPai"):
                    product_ids.append(int(item["id"]))
                    if len(product_ids) >= limit:
                        break
            if len(items) < 100:
                break
            page += 1

        _VALIDATION_STATE["total"] = len(product_ids)
        approved = 0
        blocked = 0
        for idx, product_id in enumerate(product_ids, start=1):
            product = await _fetch_bling_product_full(product_id)
            _VALIDATION_STATE["processed"] = idx
            _VALIDATION_STATE["current"] = (product or {}).get("codigo") or str(product_id)
            report = await validate_product(product_id, apply_blocking=apply_blocking, source="bulk" if apply_blocking else "preview")
            if report["status"] == "APPROVED":
                approved += 1
            else:
                blocked += 1

        finished = _now().isoformat()
        _VALIDATION_STATE.update({
            "running": False,
            "current": None,
            "last_run": {
                "status": "done",
                "started_at": started,
                "finished_at": finished,
                "total": len(product_ids),
                "processed": len(product_ids),
                "approved": approved,
                "blocked": blocked,
            },
        })
        await db.shopee_validation_runs.update_one(
            {"run_id": started},
            {"$set": {"status": "done", "finished_at": finished, "total": len(product_ids), "processed": len(product_ids), "approved": approved, "blocked": blocked}},
        )
        await add_log("success", f"Shopee validação: {approved} aprovados, {blocked} bloqueados")
    except Exception as exc:
        finished = _now().isoformat()
        _VALIDATION_STATE.update({
            "running": False,
            "current": None,
            "last_run": {"status": "error", "started_at": started, "finished_at": finished, "error": str(exc)[:240]},
        })
        await db.shopee_validation_runs.update_one(
            {"run_id": started},
            {"$set": {"status": "error", "finished_at": finished, "error": str(exc)[:240]}},
        )
        await add_log("error", f"Shopee validação falhou: {exc}")
        raise


@router.post("/credentials")
async def save_shopee_credentials(payload: ShopeeCredentialsPayload) -> dict:
    partner_id = _clean_text(payload.partner_id)
    partner_key = _clean_text(payload.partner_key)
    if not partner_id or not partner_key:
        raise HTTPException(400, "Partner ID e Partner Key são obrigatórios")
    if not partner_id.isdigit():
        raise HTTPException(400, "Partner ID deve conter apenas números")
    await db.integration_credentials.update_one(
        {"provider": "shopee"},
        {"$set": {
            "provider": "shopee",
            "partner_id": partner_id,
            "partner_key_enc": _enc(partner_key),
            "updated_at": _now().isoformat(),
        }},
        upsert=True,
    )
    await add_log("info", "Credenciais Shopee salvas")
    return {"ok": True}


@router.get("/status")
async def shopee_status() -> dict:
    doc = await _config_doc()
    latest_sync = await db.shopee_category_sync_runs.find_one({}, {"_id": 0}, sort=[("started_at", -1)])
    latest_validation = await db.shopee_validation_runs.find_one({}, {"_id": 0}, sort=[("started_at", -1)])
    mappings = await db.shopee_category_mappings.count_documents({})
    blocked = await db.shopee_validation_reports.count_documents({"status": "BLOCKED"})
    approved = await db.shopee_validation_reports.count_documents({"status": "APPROVED"})
    return {
        "configured": bool(doc and doc.get("partner_id") and doc.get("partner_key_enc")),
        "connected": bool(doc and doc.get("shop_id") and doc.get("access_token_enc")),
        "partner_id_masked": _mask_partner_id((doc or {}).get("partner_id")),
        "shop_id": (doc or {}).get("shop_id"),
        "access_token_expires_at": (doc or {}).get("access_token_expires_at"),
        "redirect_uri": SHOPEE_REDIRECT_URI,
        "category_sync": _public_state(_CATEGORY_SYNC_STATE) if _CATEGORY_SYNC_STATE.get("running") else (latest_sync or {"status": "idle"}),
        "validation_run": _public_state(_VALIDATION_STATE) if _VALIDATION_STATE.get("running") else (latest_validation or {"status": "idle"}),
        "mapping_count": mappings,
        "blocked_count": blocked,
        "approved_count": approved,
    }


@router.get("/authorize-url")
async def shopee_authorize_url(next: str = "/shopee-export") -> dict:
    doc = await _config_doc()
    if not doc or not doc.get("partner_id") or not doc.get("partner_key_enc"):
        raise HTTPException(400, "Salve Partner ID e Partner Key antes de conectar")
    path = "/api/v2/shop/auth_partner"
    timestamp = int(_now().timestamp())
    params = {
        "partner_id": int(doc["partner_id"]),
        "timestamp": timestamp,
        "sign": _sign(str(doc["partner_id"]), _dec(doc["partner_key_enc"]), path, timestamp),
        "redirect": SHOPEE_REDIRECT_URI,
    }
    return {"url": f"{SHOPEE_API_BASE_URL}{path}?{urlencode(params)}"}


@router.get("/callback")
async def shopee_callback(
    code: str | None = None,
    shop_id: int | None = None,
    main_account_id: int | None = None,
    error: str | None = None,
) -> RedirectResponse:
    if error:
        return RedirectResponse(f"{APP_BASE_URL}/shopee-export?shopee_error={error}")
    if code and main_account_id and not shop_id:
        return RedirectResponse(f"{APP_BASE_URL}/shopee-export?shopee_error=main_account_nao_suportado_autorize_pela_loja")
    if not code or not shop_id:
        return RedirectResponse(f"{APP_BASE_URL}/shopee-export?shopee_error=missing_code")
    try:
        next_path = "/shopee-export"
        doc = await _config_doc()
        if not doc:
            raise HTTPException(400, "Credenciais Shopee não configuradas")
        partner_id = str(doc.get("partner_id") or "")
        partner_key = _dec(doc.get("partner_key_enc"))
        path = "/api/v2/auth/token/get"
        timestamp = int(_now().timestamp())
        sign = _sign(partner_id, partner_key, path, timestamp)
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{SHOPEE_API_BASE_URL}{path}",
                params={"partner_id": int(partner_id), "timestamp": timestamp, "sign": sign},
                json={"code": code, "partner_id": int(partner_id), "shop_id": int(shop_id)},
                headers={"Content-Type": "application/json"},
            )
        if response.status_code >= 400:
            raise HTTPException(response.status_code, f"Shopee token exchange falhou: {response.text[:200]}")
        body = response.json()
        if body.get("error"):
            raise HTTPException(400, body.get("message") or body.get("error"))
        payload = body.get("response") or {}
        expires_at = _now() + timedelta(seconds=int(payload.get("expire_in") or 14400))
        await db.integration_credentials.update_one(
            {"provider": "shopee"},
            {"$set": {
                "shop_id": int(shop_id),
                "access_token_enc": _enc(payload.get("access_token")),
                "refresh_token_enc": _enc(payload.get("refresh_token")),
                "access_token_expires_at": expires_at.isoformat(),
                "connected_at": _now().isoformat(),
                "updated_at": _now().isoformat(),
            }},
            upsert=True,
        )
        await add_log("success", f"Shopee conectada (shop_id={shop_id})")
        return RedirectResponse(f"{APP_BASE_URL}{next_path}?shopee=connected")
    except HTTPException as exc:
        return RedirectResponse(f"{APP_BASE_URL}/shopee-export?shopee_error={str(exc.detail)[:120]}")
    except Exception as exc:
        return RedirectResponse(f"{APP_BASE_URL}/shopee-export?shopee_error={str(exc)[:120]}")


@router.post("/categories/sync")
async def start_category_sync(payload: ShopeeActionPayload) -> dict:
    if _CATEGORY_SYNC_STATE.get("running"):
        return {"ok": False, "reason": "sincronização já em execução"}
    _CATEGORY_SYNC_STATE["task"] = asyncio.create_task(_run_category_sync(payload.apply_to_bling))
    return {"ok": True, "apply_to_bling": payload.apply_to_bling}


@router.get("/categories/sync/status")
async def category_sync_status() -> dict:
    if _CATEGORY_SYNC_STATE.get("running"):
        return _public_state(_CATEGORY_SYNC_STATE)
    last = await db.shopee_category_sync_runs.find_one({}, {"_id": 0}, sort=[("started_at", -1)])
    return last or {"status": "idle"}


@router.get("/mappings")
async def list_mappings(limit: int = 200, status: str = "") -> dict:
    query = {}
    if status:
        query["status"] = status
    cur = db.shopee_category_mappings.find(query, {"_id": 0}).sort("confidence", -1).limit(limit)
    return {"items": await cur.to_list(limit)}


@router.post("/validation/run")
async def start_validation_run(payload: ShopeeActionPayload) -> dict:
    if _VALIDATION_STATE.get("running"):
        return {"ok": False, "reason": "validação já em execução"}
    _VALIDATION_STATE["task"] = asyncio.create_task(_run_validation(payload.limit, payload.apply_to_bling))
    return {"ok": True, "limit": payload.limit, "apply_to_bling": payload.apply_to_bling}


@router.get("/categories/search")
async def search_shopee_categories(q: str = "", limit: int = 30) -> dict:
    query: dict = {"is_leaf": True}
    q = _clean_text(q)
    if q:
        query["path"] = {"$regex": re.escape(q), "$options": "i"}
    cur = db.shopee_categories.find(query, {"_id": 0}).sort("path", 1).limit(limit)
    return {"items": await cur.to_list(limit)}


@router.post("/mappings/manual")
async def set_manual_mapping(payload: ManualMappingPayload) -> dict:
    config = await _config_doc()
    if not config or not config.get("shop_id"):
        raise HTTPException(400, "Loja Shopee ainda não conectada")
    shop_id = int(config["shop_id"])
    leaf = await db.shopee_categories.find_one({"shop_id": shop_id, "category_id": payload.shopee_category_id}, {"_id": 0})
    if not leaf:
        raise HTTPException(404, "Categoria Shopee não encontrada; sincronize as categorias primeiro")
    if not leaf.get("is_leaf"):
        raise HTTPException(400, "Escolha uma categoria final (folha) da Shopee")
    current = await db.shopee_category_mappings.find_one({"shop_id": shop_id, "bling_category_id": payload.bling_category_id}, {"_id": 0}) or {}
    doc = {
        "shop_id": shop_id,
        "bling_category_id": payload.bling_category_id,
        "bling_category_name": current.get("bling_category_name") or "",
        "shopee_category_id": leaf["category_id"],
        "shopee_category_name": leaf.get("name"),
        "shopee_category_path": leaf.get("path"),
        "shopee_is_leaf": True,
        "confidence": 1.0,
        "status": "manual",
        "updated_at": _now().isoformat(),
        "applied": False,
    }
    loja_id = await _get_shopee_store_id()
    doc["loja_id"] = loja_id
    if payload.apply_to_bling and loja_id:
        existing_links = await _fetch_existing_store_category_links(loja_id)
        doc.update(await _apply_mapping_to_bling(payload.bling_category_id, leaf, loja_id, existing_links))
    await db.shopee_category_mappings.update_one(
        {"shop_id": shop_id, "bling_category_id": payload.bling_category_id}, {"$set": doc}, upsert=True,
    )
    await add_log("info", f"Shopee mapeamento manual: categoria Bling {payload.bling_category_id} → {leaf.get('path')}")
    return {"ok": True, "mapping": doc}


@router.get("/validation/status")
async def validation_status() -> dict:
    if _VALIDATION_STATE.get("running"):
        return _public_state(_VALIDATION_STATE)
    last = await db.shopee_validation_runs.find_one({}, {"_id": 0}, sort=[("started_at", -1)])
    return last or {"status": "idle"}


@router.get("/validation/products")
async def validation_products(status: str = "BLOCKED", limit: int = 100) -> dict:
    query = {}
    if status:
        query["status"] = status
    cur = db.shopee_validation_reports.find(query, {"_id": 0}).sort("validated_at", -1).limit(limit)
    return {"items": await cur.to_list(limit)}


@router.post("/validation/product/{product_id}")
async def validate_single_product(product_id: int) -> dict:
    return await validate_product(product_id, apply_blocking=True, source="manual-single")
