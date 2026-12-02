"""Worker que espera o sync JohnDrop→Bling e dispara enriquecimento.

A sincronização de estoque JohnDrop é uma etapa independente após o enriquecimento,
com retry próprio para não repetir a chamada de IA.
"""
import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter

import bling_service
import bling_enrichment
from db import db
from robot_service import add_log


router = APIRouter(prefix="/enrich", tags=["enrich-pending-worker"])

POLL_INTERVAL_S = 90
MANUAL_DISCOVERY_INTERVAL_S = 300
MANUAL_DISCOVERY_MAX_QUEUE = 10
MAX_ATTEMPTS = 80
MIN_IMAGES_REQUIRED = 1

_WORKER_STATE = {
    "running": False,
    "last_tick": None,
    "last_manual_discovery": None,
    "last_manual_discovery_count": 0,
    "task": None,
}
_NEXT_MANUAL_DISCOVERY_AT = 0.0


def _is_totyshop_bling_integration(item: dict) -> bool:
    """True only for a JohnDrop product linked to TotyShop-Bling."""
    text = f"{item.get('canal') or ''} {item.get('integracao') or ''}"
    compact = re.sub(r"[^a-z0-9]+", "", text.casefold())
    return "totyshopbling" in compact


def _source_text_for_enrichment(item: dict, product: dict) -> tuple[str, str]:
    """Choose raw title/description for queued products."""
    title = (item.get("raw_title") or product.get("nome") or "").strip()
    description = (
        item.get("raw_description")
        or product.get("descricao")
        or product.get("descricaoCurta")
        or ""
    ).strip()
    return title, description


def _nested_text(value) -> str:
    """Flatten Bling supplier/observation values, which vary by API shape."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(_nested_text(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return " ".join(_nested_text(v) for v in value)
    return ""


def _is_johndrop_item(item: dict, product: Optional[dict] = None) -> bool:
    """Recognize JohnDrop from queue metadata or the supplier data Bling returns.

    Bling uses both spellings visible in its UI ("Jonhdrop" in Observações and
    "JONH VARIEDADES" as supplier). Keep a confirmed classification on the queue
    item so stock-only retries do not need to rerun enrichment or reclassify it.
    """
    if item.get("stock_sync_johndrop") is True:
        return True
    source = re.sub(r"[^a-z0-9]+", "", (item.get("source") or "").casefold())
    if source in {"manualjohndrop", "johndropbot", "johndrop"}:
        return True
    supplier = re.sub(r"[^a-z0-9]+", "", (item.get("supplier_name") or "").casefold())
    if any(token in supplier for token in ("johndrop", "jonhdrop", "jonhvariedades", "johnvariedades")):
        return True
    if not product:
        return False

    observations = " ".join(
        _nested_text(product.get(key))
        for key in ("observacoes", "observacao", "observacoesInternas", "observacaoInterna")
    )
    observation_key = re.sub(r"[^a-z0-9]+", "", observations.casefold())
    if "johndrop" in observation_key or "jonhdrop" in observation_key:
        return True

    supplier_data = " ".join(
        _nested_text(product.get(key))
        for key in ("fornecedor", "fornecedores", "supplier", "suppliers")
    )
    supplier_key = re.sub(r"[^a-z0-9]+", "", supplier_data.casefold())
    return any(token in supplier_key for token in ("johndrop", "jonhdrop", "jonhvariedades", "johnvariedades"))


async def _apply_johndrop_stock(item: dict, raw_description: str = "") -> dict:
    """Read and apply one SKU's JohnDrop stock; errors are safe to retry."""
    if not _is_johndrop_item(item):
        return {"ok": True, "skipped": True, "reason": "fornecedor não é JohnDrop"}
    try:
        import johndrop_stock
        return await johndrop_stock.sync_sku_stock(item.get("sku") or "", raw_description)
    except Exception as exc:
        await add_log("warning", f"Sync automático de estoque falhou para {item.get('sku')}: {str(exc)[:160]}")
        return {"ok": False, "reason": str(exc)[:160]}


async def _retry_pending_stock_syncs() -> None:
    """Retry stock-only failures without rerunning the enrichment/AI flow."""
    rows = await db.enrich_pending.find(
        {"status": "done", "stock_sync_status": "pending"}, {"_id": 0},
    ).sort("stock_sync_last_attempt", 1).to_list(20)
    for item in rows:
        sku = item.get("sku") or ""
        now = datetime.now(timezone.utc).isoformat()
        claim = await db.enrich_pending.update_one(
            {"sku": sku, "status": "done", "stock_sync_status": "pending"},
            {"$set": {"stock_sync_status": "processing", "stock_sync_last_attempt": now}},
        )
        if not getattr(claim, "modified_count", 0):
            continue
        try:
            raw = await db.product_raw.find_one({"sku": sku}, {"_id": 0, "raw_description": 1})
            result = await _apply_johndrop_stock(
                item, (raw or {}).get("raw_description") or item.get("raw_description") or "",
            )
        except Exception as exc:
            result = {"ok": False, "reason": str(exc)[:160]}
        if result.get("ok"):
            await db.enrich_pending.update_one(
                {"sku": sku, "status": "done"},
                {"$set": {
                    "stock_sync_status": "done",
                    "stock_sync_finished_at": datetime.now(timezone.utc).isoformat(),
                    "stock_sync_result": result.get("report") or {"stock": result.get("stock")},
                }, "$unset": {"stock_sync_error": ""}},
            )
        else:
            await db.enrich_pending.update_one(
                {"sku": sku, "status": "done"},
                {"$set": {
                    "stock_sync_status": "pending",
                    "stock_sync_error": str(result.get("reason") or "falha desconhecida")[:200],
                    "stock_sync_last_attempt": datetime.now(timezone.utc).isoformat(),
                }, "$inc": {"stock_sync_attempts": 1}},
            )


async def _discover_manual_johndrop_products() -> int:
    """Queue untracked products manually created in JohnDrop for TotyShop-Bling."""
    try:
        import johndrop_bot
        import johndrop_export
        from playwright.async_api import async_playwright
    except Exception as exc:
        await add_log("warning", f"Monitor manual JohnDrop indisponível: {exc}")
        return 0

    creds = await johndrop_bot.get_johndrop_credentials()
    if not creds or not creds.get("username") or not creds.get("password"):
        return 0

    rows: list[dict] = []
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
                env=johndrop_bot.pw_env(),
            )
            try:
                context = await browser.new_context()
                page = await context.new_page()
                await johndrop_export._login(page, creds["username"], creds["password"])
                await johndrop_export._goto(page, johndrop_export.PRODUCTS_URL, creds)
                try:
                    await page.evaluate(johndrop_export._SET_PAGE_SIZE_JS, "100")
                    await page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                await page.wait_for_selector("table tbody tr", timeout=15000)
                table = await page.evaluate(johndrop_export._READ_TABLE_JS)
                rows = johndrop_export.parse_list_rows(table.get("headers") or [], table.get("rows") or [])
            finally:
                await browser.close()
    except Exception as exc:
        await add_log("info", f"Monitor manual JohnDrop: não foi possível ler a lista ({str(exc)[:160]})")
        return 0

    queued = 0
    for item in rows:
        if queued >= MANUAL_DISCOVERY_MAX_QUEUE or not _is_totyshop_bling_integration(item):
            continue
        sku = (item.get("sku") or "").strip()
        if not sku:
            continue
        tracked = await db.enrich_pending.find_one({"sku": sku}, {"_id": 1})
        completed = await db.bling_enrichment_logs.find_one({"sku": sku, "status": "success"}, {"_id": 1})
        if tracked or completed:
            continue
        await db.enrich_pending.update_one(
            {"sku": sku},
            {"$set": {
                "sku": sku, "raw_title": (item.get("nome") or "").strip(), "raw_description": "",
                "johndrop_id": item.get("jonhdrop_id") or None, "cost": None, "images": [],
                "source": "manual_johndrop", "status": "pending",
                "queued_at": datetime.now(timezone.utc).isoformat(), "attempts": 0,
            }}, upsert=True,
        )
        queued += 1
        await add_log("info", f"Produto manual JohnDrop detectado: {sku}. Aguardando sync→Bling para enriquecer.")
    return queued


async def _find_in_bling(sku: str) -> Optional[dict]:
    try:
        r = await bling_service.bling_request("GET", "/produtos", params={"codigo": sku, "limite": 1})
        if r.status_code >= 400:
            return None
        items = (r.json() or {}).get("data") or []
        if not items:
            return None
        fr = await bling_service.bling_request("GET", f"/produtos/{items[0].get('id')}")
        if fr.status_code >= 400:
            return None
        return (fr.json() or {}).get("data") or None
    except Exception:
        return None


async def _is_ready_for_enrichment(product: dict) -> tuple[bool, str]:
    """Wait until at least one synced image is present before enrichment."""
    imgs = (product.get("midia") or {}).get("imagens") or {}
    n_imgs = len(imgs.get("internas") or []) + len(imgs.get("externas") or [])
    return (True, f"images={n_imgs}") if n_imgs >= MIN_IMAGES_REQUIRED else (False, "no_images")


async def _tick() -> None:
    """Process pending enrichment and independently retry stock-only failures."""
    global _NEXT_MANUAL_DISCOVERY_AT
    await _retry_pending_stock_syncs()
    now_monotonic = time.monotonic()
    if now_monotonic >= _NEXT_MANUAL_DISCOVERY_AT:
        _NEXT_MANUAL_DISCOVERY_AT = now_monotonic + MANUAL_DISCOVERY_INTERVAL_S
        try:
            detected = await _discover_manual_johndrop_products()
            _WORKER_STATE["last_manual_discovery"] = datetime.now(timezone.utc).isoformat()
            _WORKER_STATE["last_manual_discovery_count"] = detected
        except Exception as exc:
            await add_log("warning", f"Monitor manual JohnDrop falhou: {str(exc)[:160]}")

    pending = await db.enrich_pending.find({"status": "pending"}, {"_id": 0}).sort("queued_at", 1).to_list(50)
    for item in pending:
        sku = item["sku"]
        product = await _find_in_bling(sku)
        if not product:
            await db.enrich_pending.update_one(
                {"sku": sku}, {"$set": {"last_check": datetime.now(timezone.utc).isoformat(), "last_status": "not_in_bling"}, "$inc": {"attempts": 1}},
            )
            continue
        ready, reason = await _is_ready_for_enrichment(product)
        if not ready:
            await db.enrich_pending.update_one(
                {"sku": sku}, {"$set": {"last_check": datetime.now(timezone.utc).isoformat(), "last_status": "waiting_images", "product_id": product.get("id")}, "$inc": {"attempts": 1}},
            )
            continue
        raw_title, raw_description = _source_text_for_enrichment(item, product)
        if not raw_description.strip():
            await db.enrich_pending.update_one(
                {"sku": sku}, {"$set": {"last_check": datetime.now(timezone.utc).isoformat(), "last_status": "waiting_description", "product_id": product.get("id")}, "$inc": {"attempts": 1}},
            )
            continue

        await db.enrich_pending.update_one(
            {"sku": sku}, {"$set": {"status": "processing", "started_at": datetime.now(timezone.utc).isoformat(), "ready_reason": reason}},
        )
        await add_log("info", f"Produto {sku} pronto no Bling ({reason}) — iniciando enriquecimento")
        try:
            result = await bling_enrichment.enrich_product_by_sku(
                sku, raw_title, raw_description,
                johndrop_id=item.get("supplier_code") or item.get("johndrop_id"),
                cost=item.get("cost"), supplier_name=item.get("supplier_name"),
            )
            if result.get("ok"):
                await db.enrich_pending.update_one(
                    {"sku": sku}, {"$set": {
                        "status": "done", "finished_at": datetime.now(timezone.utc).isoformat(),
                        "description_status": "complete", "description_bullets": result.get("description_bullets", 0),
                        "result": {"product_id": result.get("product_id"), "variations": result.get("variations_created", 0)},
                    }},
                )
                # The Bling detail page is authoritative: enrichment links the
                # supplier and writes the JohnDrop integration ID to Observações.
                enriched_product = await _find_in_bling(sku) or product
                if _is_johndrop_item(item, enriched_product):
                    await db.enrich_pending.update_one(
                        {"sku": sku}, {"$set": {
                            "stock_sync_johndrop": True,
                            "stock_sync_status": "pending",
                            "stock_sync_attempts": 0,
                        }},
                    )
                    await _retry_pending_stock_syncs()
                else:
                    await db.enrich_pending.update_one(
                        {"sku": sku}, {"$set": {
                            "stock_sync_status": "skipped",
                            "stock_sync_skip_reason": "produto não identificado como JohnDrop no Bling",
                        }},
                    )
            elif result.get("needs_ai_retry"):
                await db.enrich_pending.update_one(
                    {"sku": sku}, {"$set": {"status": "waiting_ai", "product_id": result.get("product_id") or product.get("id"),
                        "last_status": "waiting_ai", "last_error": str(result.get("reason", "descrição aguardando IA")),
                        "last_check": datetime.now(timezone.utc).isoformat(), "needs_llm_retry": True}},
                )
            elif result.get("needs_review"):
                await db.enrich_pending.update_one(
                    {"sku": sku}, {"$set": {"status": "needs_review", "product_id": result.get("product_id") or product.get("id"),
                        "last_status": "needs_review", "last_error": str(result.get("reason", "revisão necessária")),
                        "last_check": datetime.now(timezone.utc).isoformat()}},
                )
            else:
                await db.enrich_pending.update_one(
                    {"sku": sku}, {"$set": {"status": "pending", "last_status": "enrich_failed",
                        "last_error": str(result.get("reason", "unknown")), "last_check": datetime.now(timezone.utc).isoformat()}},
                )
        except Exception as exc:
            await db.enrich_pending.update_one(
                {"sku": sku}, {"$set": {"status": "pending", "last_status": "exception", "last_error": str(exc)[:200], "last_check": datetime.now(timezone.utc).isoformat()}},
            )

    await db.enrich_pending.update_many(
        {"status": "pending", "attempts": {"$gte": MAX_ATTEMPTS}},
        {"$set": {"status": "giveup", "finished_at": datetime.now(timezone.utc).isoformat()}},
    )


async def _loop() -> None:
    _WORKER_STATE["running"] = True
    while _WORKER_STATE["running"]:
        try:
            await _tick()
        except Exception as exc:
            await add_log("error", f"Worker enrich tick crashed: {exc}")
        _WORKER_STATE["last_tick"] = datetime.now(timezone.utc).isoformat()
        await asyncio.sleep(POLL_INTERVAL_S)


def start_worker() -> None:
    if _WORKER_STATE.get("task") and not _WORKER_STATE["task"].done():
        return
    _WORKER_STATE["task"] = asyncio.create_task(_loop())


@router.get("/queue")
async def list_queue(status: Optional[str] = None, limit: int = 100) -> dict:
    q = {"status": status} if status else {}
    cur = db.enrich_pending.find(q, {"_id": 0}).sort("queued_at", -1).limit(limit)
    items = await cur.to_list(limit)
    summary = {
        "pending": await db.enrich_pending.count_documents({"status": "pending"}),
        "processing": await db.enrich_pending.count_documents({"status": "processing"}),
        "waiting_ai": await db.enrich_pending.count_documents({"status": "waiting_ai"}),
        "needs_review": await db.enrich_pending.count_documents({"status": "needs_review"}),
        "done": await db.enrich_pending.count_documents({"status": "done"}),
        "giveup": await db.enrich_pending.count_documents({"status": "giveup"}),
        "stock_sync_pending": await db.enrich_pending.count_documents({"status": "done", "stock_sync_status": "pending"}),
    }
    return {"items": items, "summary": summary, "worker": {
        "running": bool(_WORKER_STATE.get("running")), "last_tick": _WORKER_STATE.get("last_tick"),
        "poll_interval_s": POLL_INTERVAL_S, "last_manual_discovery": _WORKER_STATE.get("last_manual_discovery"),
        "last_manual_discovery_count": _WORKER_STATE.get("last_manual_discovery_count", 0),
    }}


@router.post("/queue/{sku}/retry")
async def retry_item(sku: str) -> dict:
    item = await db.enrich_pending.find_one({"sku": sku}, {"_id": 0, "status": 1, "stock_sync_status": 1})
    if not item:
        return {"ok": False, "reason": "sku não está na fila"}
    if item.get("status") == "done" and item.get("stock_sync_status") == "pending":
        await db.enrich_pending.update_one(
            {"sku": sku, "status": "done"},
            {"$set": {"stock_sync_status": "pending", "stock_sync_last_attempt": None}},
        )
        asyncio.create_task(_retry_pending_stock_syncs())
        return {"ok": True, "retry": "stock_only"}
    await db.enrich_pending.update_one(
        {"sku": sku}, {"$set": {"status": "pending", "attempts": 0, "last_error": None}, "$unset": {"completion_issues": ""}},
    )
    return {"ok": True, "retry": "enrichment"}


@router.delete("/queue/{sku}")
async def remove_item(sku: str) -> dict:
    r = await db.enrich_pending.delete_one({"sku": sku})
    return {"ok": True, "deleted": r.deleted_count}


@router.post("/queue/tick-now")
async def trigger_tick() -> dict:
    """Force an immediate tick (useful for testing — don't wait 90s)."""
    asyncio.create_task(_tick())
    return {"ok": True, "triggered": True}
