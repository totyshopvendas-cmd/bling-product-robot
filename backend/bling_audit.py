"""Bling catalog audit and safe repair plan.

This module never deletes products automatically. It builds a review queue for
suspected wrong registrations and can apply only safe metadata corrections
(brand + existing enrichment core fields) after the operator reviews the preview.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import bling_enrichment
import bling_service
from db import db
from robot_service import add_log


router = APIRouter(prefix="/bling-audit", tags=["bling-audit"])

SAFE_BATCH_LIMIT = 50


class AuditStartRequest(BaseModel):
    full_catalog: bool = True
    max_products: int = Field(default=5000, ge=1, le=50000)


class ApplySafeRequest(BaseModel):
    max_products: int = Field(default=50, ge=1, le=SAFE_BATCH_LIMIT)


class AuditState:
    def __init__(self):
        self.state = "idle"
        self.started_at = None
        self.finished_at = None
        self.current = None
        self.scanned = 0
        self.needs_brand = 0
        self.needs_ai = 0
        self.delete_review = 0
        self.safe_applied = 0
        self.failed = 0
        self.message = None
        self.last_action = None
        self.task: Optional[asyncio.Task] = None

    def reset(self, action: str):
        self.state = "running"
        self.started_at = datetime.now(timezone.utc)
        self.finished_at = None
        self.current = None
        self.scanned = 0
        self.needs_brand = 0
        self.needs_ai = 0
        self.delete_review = 0
        self.safe_applied = 0
        self.failed = 0
        self.message = None
        self.last_action = action

    def finish(self):
        if self.state == "running":
            self.state = "idle"
        self.finished_at = datetime.now(timezone.utc)

    def to_dict(self):
        return {
            "state": self.state,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "current": self.current,
            "scanned": self.scanned,
            "needs_brand": self.needs_brand,
            "needs_ai": self.needs_ai,
            "delete_review": self.delete_review,
            "safe_applied": self.safe_applied,
            "failed": self.failed,
            "message": self.message,
            "last_action": self.last_action,
        }


audit_state = AuditState()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _source_name(raw: Optional[dict], dropper: Optional[dict]) -> str:
    if dropper or (raw or {}).get("source") == "dropper":
        return "dropper"
    if raw:
        return raw.get("source") or "johndrop"
    return "unknown"


def _clean_brand(brand: str) -> str:
    brand = re.sub(r"\s+", " ", brand or "").strip(" -:.;")
    if brand.lower() in {"", "generico", "genérico", "sem marca", "não informado"}:
        return "Generico"
    return brand[:80]


async def _source_docs(sku: str) -> tuple[Optional[dict], Optional[dict]]:
    raw = await db.product_raw.find_one({"sku": sku}, {"_id": 0})
    dropper = await db.dropper_products.find_one({"sku": sku}, {"_id": 0})
    return raw, dropper


def _desired_brand(product: dict, raw: Optional[dict], dropper: Optional[dict]) -> str:
    text_title = (dropper or raw or {}).get("raw_title") or product.get("nome") or product.get("codigo") or ""
    text_desc = (dropper or raw or {}).get("raw_description") or product.get("descricaoCurta") or ""
    brand = bling_enrichment._extract_brand(text_title, text_desc, (raw or {}).get("image_inspection"))
    return _clean_brand(brand)


def _has_useful_description(product: dict) -> bool:
    desc = (product.get("descricaoCurta") or "") + " " + (product.get("descricaoComplementar") or "")
    text = re.sub(r"<[^>]+>", " ", desc)
    return len(re.sub(r"\s+", " ", text).strip()) >= 220


def _field_gaps(product: dict) -> list[str]:
    gaps = []
    if not _has_useful_description(product):
        gaps.append("descrição/benefícios para marketplace")
    if not (product.get("marca") or "").strip():
        gaps.append("marca")
    if not (product.get("categoria") or {}).get("id"):
        gaps.append("categoria")
    dims = product.get("dimensoes") or {}
    if not product.get("pesoBruto") and not product.get("pesoLiquido"):
        gaps.append("peso")
    altura = float(dims.get("altura") or 0)
    largura = float(dims.get("largura") or 0)
    comprimento = float(dims.get("profundidade") or dims.get("comprimento") or 0)
    if not (altura > 0 and largura > 0 and comprimento > 0):
        gaps.append("medidas")
    imgs = ((product.get("midia") or {}).get("imagens") or {})
    if not (imgs.get("internas") or imgs.get("externas")):
        gaps.append("imagem")
    return gaps


def _suspect_wrong(product: dict, raw: Optional[dict], dropper: Optional[dict]) -> list[str]:
    reasons = []
    sku = (product.get("codigo") or "").strip()
    if not raw and not dropper:
        reasons.append("sem origem JohnDrop/Dropper salva para comparação")
    name = (product.get("nome") or "").lower()
    source_title = ((dropper or raw or {}).get("raw_title") or "").lower()
    if source_title and name:
        source_words = {w for w in re.findall(r"[a-zà-ÿ0-9]{4,}", source_title) if w not in {"produto", "para", "com"}}
        name_words = set(re.findall(r"[a-zà-ÿ0-9]{4,}", name))
        if source_words and len(source_words & name_words) / max(1, min(len(source_words), 8)) < 0.2:
            reasons.append("nome no Bling parece não combinar com a origem")
    if re.search(r"\b(COD|SKU|REF)\b", sku, re.IGNORECASE):
        reasons.append("SKU parece placeholder/código inválido")
    return reasons


def _safe_patch_from_actions(actions: list[dict], current: dict) -> dict:
    """Build a Bling PATCH only from explicitly previewed safe actions.

    Never clears GTIN, EAN, price, stock, dimensions, images or existing brand
    unless the preview contains a brand action.
    """
    patch = {}
    for action in actions or []:
        atype = action.get("type")
        if atype == "brand":
            to = _clean_brand(action.get("to") or "")
            current_brand = (current.get("marca") or "").strip()
            if to and (not current_brand or current_brand.lower() != to.lower()):
                patch["marca"] = to
        elif atype == "tipoProducao":
            if str(current.get("tipoProducao") or "").upper() != "T":
                patch["tipoProducao"] = "T"
        elif atype == "condicao":
            if int(current.get("condicao") or 0) != 1:
                patch["condicao"] = 1
    return patch


def _friendly_bling_error(error: Exception) -> str:
    raw = ""
    if isinstance(error, HTTPException):
        if error.status_code == 401:
            return "Token Bling expirou ou foi invalidado — reconecte o Bling em Configurações antes de continuar."
        raw = str(error.detail)
    else:
        raw = str(error)
    low = raw.lower()
    if any(marker in low for marker in ["conexão mantida", "temporariamente indisponível", "temporária", "tente novamente", "recusou a chamada"]):
        return raw[:260]
    if any(marker in low for marker in ["invalid_token", "401", "bling 401", "reconecte"]):
        return "Token Bling expirou ou foi invalidado — reconecte o Bling em Configurações antes de rodar a auditoria."
    if "bling não está conectado" in low or "nao esta conectado" in low:
        return "Bling não está conectado — conecte em Configurações antes de rodar a auditoria."
    return raw[:260]


def _is_bling_auth_error(error: Exception) -> bool:
    if isinstance(error, HTTPException) and error.status_code == 401:
        return True
    friendly = _friendly_bling_error(error).lower()
    return "reconecte" in friendly and "bling" in friendly


def _is_bling_blocking_error(error: Exception) -> bool:
    if isinstance(error, HTTPException) and error.status_code in {401, 502, 503}:
        return True
    text = str(error).lower()
    return "bling" in text and any(marker in text for marker in ["conexão mantida", "temporariamente", "recusou"])


async def _ensure_bling_ready_for_audit() -> None:
    doc = await bling_service.get_token_doc()
    if not doc:
        raise HTTPException(status_code=400, detail="Bling não está conectado — conecte em Configurações antes de rodar a auditoria.")
    if doc.get("needs_reconnect"):
        raise HTTPException(status_code=400, detail="Token Bling expirou — reconecte o Bling em Configurações antes de rodar a auditoria.")


async def _fetch_full_products(max_products: Optional[int] = None) -> list[dict]:
    products = []
    page = 1
    while max_products is None or len(products) < max_products:
        resp = await bling_service.bling_request("GET", "/produtos", params={"pagina": page, "limite": 100})
        if resp.status_code >= 400:
            raise HTTPException(resp.status_code, resp.text[:400])
        items = (resp.json() or {}).get("data") or []
        if not items:
            break
        for item in items:
            pid = item.get("id")
            if not pid:
                continue
            full = await bling_enrichment._fetch_bling_product_full(pid)
            if full:
                products.append(full)
                if max_products is not None and len(products) >= max_products:
                    break
        if len(items) < 100:
            break
        page += 1
    return products


async def _build_issue(product: dict) -> dict:
    sku = (product.get("codigo") or "").strip()
    raw, dropper = await _source_docs(sku)
    source = _source_name(raw, dropper)
    desired_brand = _desired_brand(product, raw, dropper)
    current_brand = _clean_brand(product.get("marca") or "")
    gaps = _field_gaps(product)
    delete_reasons = _suspect_wrong(product, raw, dropper)
    safe_actions = []
    current_brand_raw = (product.get("marca") or "").strip()
    if not current_brand_raw:
        safe_actions.append({"type": "brand", "from": "", "to": desired_brand or "Generico"})
    elif desired_brand != "Generico" and current_brand.lower() != desired_brand.lower():
        safe_actions.append({"type": "brand", "from": current_brand or "", "to": desired_brand})
    if str(product.get("tipoProducao") or "").upper() != "T":
        safe_actions.append({"type": "tipoProducao", "to": "T"})
    if int(product.get("condicao") or 0) != 1:
        safe_actions.append({"type": "condicao", "to": 1})
    needs_ai = any(g in gaps for g in ["descrição/benefícios para marketplace", "categoria"])
    return {
        "id": str(uuid.uuid4()),
        "product_id": product.get("id"),
        "sku": sku,
        "name": product.get("nome") or "",
        "source": source,
        "current_brand": current_brand,
        "desired_brand": desired_brand,
        "field_gaps": gaps,
        "safe_actions": safe_actions,
        "needs_ai": needs_ai,
        "delete_review_required": bool(delete_reasons),
        "delete_reasons": delete_reasons,
        "status": "pending",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }


async def _run_preview(req: AuditStartRequest):
    audit_state.reset("preview")
    try:
        products = await _fetch_full_products(None if req.full_catalog else req.max_products)
        for product in products:
            sku = product.get("codigo") or str(product.get("id"))
            audit_state.current = sku
            issue = await _build_issue(product)
            if issue["safe_actions"] or issue["field_gaps"] or issue["delete_review_required"]:
                await db.bling_audit_issues.update_one(
                    {"product_id": issue["product_id"], "sku": issue["sku"]},
                    {"$set": issue},
                    upsert=True,
                )
            audit_state.scanned += 1
            if any(a.get("type") == "brand" for a in issue["safe_actions"]):
                audit_state.needs_brand += 1
            if issue["needs_ai"]:
                audit_state.needs_ai += 1
            if issue["delete_review_required"]:
                audit_state.delete_review += 1
        await add_log("success", f"Auditoria Bling: {audit_state.scanned} produtos varridos; {audit_state.needs_brand} marcas para corrigir")
    except Exception as e:
        audit_state.state = "error"
        audit_state.message = _friendly_bling_error(e)
        await add_log("error", f"Auditoria Bling falhou: {str(e)[:180]}")
    finally:
        audit_state.finish()


async def _run_apply_safe(req: ApplySafeRequest):
    audit_state.reset("apply_safe")
    try:
        docs = await db.bling_audit_issues.find({
            "safe_actions": {"$ne": []},
            "delete_review_required": False,
            "status": "pending",
        }, {"_id": 0}).limit(req.max_products).to_list(req.max_products)
        for doc in docs:
            audit_state.current = doc.get("sku")
            try:
                full = await bling_enrichment._fetch_bling_product_full(doc["product_id"])
                if not full:
                    audit_state.failed += 1
                    continue
                patch_payload = _safe_patch_from_actions(doc.get("safe_actions") or [], full)
                if not patch_payload:
                    await db.bling_audit_issues.update_one(
                        {"id": doc["id"]},
                        {"$set": {"status": "no_safe_action", "updated_at": _now_iso()}},
                    )
                    continue
                resp = await bling_service.bling_request("PATCH", f"/produtos/{doc['product_id']}", json=patch_payload)
                if getattr(resp, "status_code", None) == 401:
                    raise HTTPException(status_code=502, detail="Bling recusou a chamada após renovação; conexão mantida, tente novamente")
                ok = resp.status_code < 400
                if ok:
                    audit_state.safe_applied += 1
                    await db.bling_audit_issues.update_one(
                        {"id": doc["id"]},
                        {"$set": {"status": "safe_applied", "updated_at": _now_iso()}},
                    )
                else:
                    audit_state.failed += 1
            except Exception as item_error:
                if _is_bling_auth_error(item_error) or _is_bling_blocking_error(item_error):
                    audit_state.failed += 1
                    raise item_error
                audit_state.failed += 1
        await add_log("success", f"Auditoria Bling: {audit_state.safe_applied} correções seguras aplicadas")
    except Exception as e:
        audit_state.state = "error"
        audit_state.message = _friendly_bling_error(e)
    finally:
        audit_state.finish()


@router.get("/status")
async def status() -> dict:
    counts = {
        "issues": await db.bling_audit_issues.count_documents({}),
        "safe_pending": await db.bling_audit_issues.count_documents({"safe_actions": {"$ne": []}, "status": "pending", "delete_review_required": False}),
        "brand_pending": await db.bling_audit_issues.count_documents({"safe_actions.type": "brand", "status": "pending", "delete_review_required": False}),
        "delete_review": await db.bling_audit_issues.count_documents({"delete_review_required": True, "status": "pending"}),
        "needs_ai": await db.bling_audit_issues.count_documents({"needs_ai": True, "status": "pending"}),
    }
    return {**audit_state.to_dict(), "counts": counts}


@router.post("/preview/start")
async def preview_start(req: AuditStartRequest) -> dict:
    if audit_state.state == "running":
        raise HTTPException(409, "Auditoria já está em execução")
    try:
        await _ensure_bling_ready_for_audit()
    except HTTPException as e:
        audit_state.state = "error"
        audit_state.message = _friendly_bling_error(e)
        audit_state.last_action = "preview"
        raise e
    audit_state.task = asyncio.create_task(_run_preview(req))
    return {"ok": True, "started": True, "action": "preview", "max_products": req.max_products}


@router.get("/issues")
async def issues(kind: str = "all", limit: int = 100) -> list[dict]:
    q = {}
    if kind == "safe":
        q = {"safe_actions": {"$ne": []}}
    elif kind == "delete":
        q = {"delete_review_required": True}
    elif kind == "ai":
        q = {"needs_ai": True}
    return await db.bling_audit_issues.find(q, {"_id": 0}).sort("updated_at", -1).limit(min(limit, 500)).to_list(min(limit, 500))


@router.post("/safe-corrections/start")
async def safe_corrections_start(req: ApplySafeRequest) -> dict:
    if audit_state.state == "running":
        raise HTTPException(409, "Auditoria já está em execução")
    try:
        await _ensure_bling_ready_for_audit()
    except HTTPException as e:
        audit_state.state = "error"
        audit_state.message = _friendly_bling_error(e)
        audit_state.last_action = "apply_safe"
        raise e
    audit_state.task = asyncio.create_task(_run_apply_safe(req))
    return {"ok": True, "started": True, "action": "apply_safe", "max_products": req.max_products}


@router.post("/delete-plan/{issue_id}/approve")
async def approve_delete_plan(issue_id: str) -> dict:
    # Approval only marks review; actual deletion/recreation is intentionally not
    # implemented until the user explicitly asks after reviewing the queue.
    res = await db.bling_audit_issues.update_one(
        {"id": issue_id, "delete_review_required": True},
        {"$set": {"status": "delete_approved_pending_manual_execution", "updated_at": _now_iso()}},
    )
    return {"ok": res.modified_count > 0, "executed_delete": False}