"""Cache of JohnDrop "Meus Produtos" IDs (SKU → Id column) in Mongo.

The Id shown in app.jonhdrop.com.br/dashboard/product is what must be written
into Bling (aba Fornecedor + ID do fornecedor em cada loja).
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone, timedelta
from typing import List, Optional

if os.path.isdir("/pw-browsers") and not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "/pw-browsers"
if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "ms-playwright"
    )

from db import db
from robot_service import add_log

COLLECTION = "johndrop_products"
PENDING = "multistore_pending"
STALE_AFTER = timedelta(hours=6)
MIN_REFRESH_GAP = timedelta(minutes=10)
_refresh_lock = asyncio.Lock()
_state: dict = {"running": False, "last_error": None, "last_attempt": None}


def _norm(sku: str) -> str:
    return (sku or "").strip().upper()


async def store_catalog_items(items: List[dict]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    count = 0
    for it in items:
        jd_id = it.get("johndrop_id")
        sku = _norm(it.get("sku"))
        if not jd_id or not sku:
            continue
        await db[COLLECTION].update_one(
            {"sku": sku},
            {"$set": {"sku": sku, "johndrop_id": str(jd_id), "name": it.get("name") or "",
                      "price": it.get("price"), "stock": it.get("stock"), "updated_at": now}},
            upsert=True,
        )
        count += 1
    if count:
        await db.settings.update_one(
            {"key": "johndrop_products_refresh"},
            {"$set": {"key": "johndrop_products_refresh", "value": {"at": now, "count": count}}},
            upsert=True,
        )
    return count


async def get_johndrop_id(sku: str) -> Optional[str]:
    doc = await db[COLLECTION].find_one({"sku": _norm(sku)}, {"_id": 0, "johndrop_id": 1})
    return (doc or {}).get("johndrop_id")


async def status() -> dict:
    meta = await db.settings.find_one({"key": "johndrop_products_refresh"}, {"_id": 0})
    total = await db[COLLECTION].count_documents({})
    val = (meta or {}).get("value") or {}
    return {
        "total": total,
        "last_refresh_at": val.get("at"),
        "last_refresh_count": val.get("count"),
        "pending_without_id": await db[PENDING].count_documents({}),
        "running": _state["running"],
        "last_error": _state["last_error"],
    }


async def is_stale() -> bool:
    meta = await db.settings.find_one({"key": "johndrop_products_refresh"}, {"_id": 0})
    at = ((meta or {}).get("value") or {}).get("at")
    if not at:
        return True
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(at) > STALE_AFTER
    except ValueError:
        return True


async def refresh() -> dict:
    """Login on JohnDrop, walk 'Meus Produtos' and persist SKU → Id."""
    if _refresh_lock.locked():
        async with _refresh_lock:
            return await status()
    async with _refresh_lock:
        _state["running"] = True
        _state["last_error"] = None
        _state["last_attempt"] = datetime.now(timezone.utc)
        count = 0
        try:
            from playwright.async_api import async_playwright
            from johndrop_bot import get_johndrop_credentials, _ensure_chromium_installed
            from stock_sync_bot import _scrape_catalog, JOHNDROP_LOGIN_URL

            creds = await get_johndrop_credentials()
            if not creds or not creds.get("username"):
                raise RuntimeError("Credenciais JohnDrop não configuradas")
            await _ensure_chromium_installed()
            await add_log("info", "IDs JohnDrop: abrindo 'Meus Produtos'...")
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                try:
                    page = await (await browser.new_context()).new_page()
                    await page.goto(JOHNDROP_LOGIN_URL, wait_until="networkidle", timeout=60000)
                    await page.fill('input[type="email"], input[name="email"]', creds["username"])
                    await page.fill('input[type="password"], input[name="password"]', creds["password"])
                    async with page.expect_navigation(wait_until="networkidle", timeout=60000):
                        await page.click('button[type="submit"]')
                    if "login" in page.url.lower():
                        raise RuntimeError("Login JohnDrop falhou")
                    items = await _scrape_catalog(page)
                finally:
                    await browser.close()
            count = await store_catalog_items(items)
            await add_log("success", f"IDs JohnDrop: {count} SKUs atualizados de 'Meus Produtos'")
        except Exception as e:
            _state["last_error"] = str(e)[:200]
            await add_log("error", f"IDs JohnDrop: falha ao atualizar — {str(e)[:160]}")
        finally:
            _state["running"] = False
    if count:
        await _retry_pending()
    return await status()


async def mark_pending(sku: str, product_id: int) -> None:
    """SKU processado sem ID JohnDrop — será completado após o próximo refresh."""
    await db[PENDING].update_one(
        {"sku": _norm(sku)},
        {"$set": {"sku": _norm(sku), "product_id": product_id,
                  "queued_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )


async def clear_pending(sku: str) -> None:
    await db[PENDING].delete_one({"sku": _norm(sku)})


async def pending_count() -> int:
    return await db[PENDING].count_documents({})


async def _retry_pending() -> None:
    """Reaplica fornecedor + multiloja nos SKUs que agora têm ID."""
    import bling_enrichment
    docs = await db[PENDING].find({}, {"_id": 0}).to_list(500)
    done = 0
    for d in docs:
        jd = await get_johndrop_id(d["sku"])
        if not jd:
            continue
        res = await bling_enrichment.apply_supplier_and_stores(d["product_id"], d["sku"], None, jd, None)
        if res.get("ok"):
            done += 1
    if docs:
        await add_log("info", f"IDs JohnDrop: {done}/{len(docs)} produtos pendentes completados com ID do fornecedor")


def _can_refresh_now() -> bool:
    last = _state.get("last_attempt")
    return not last or datetime.now(timezone.utc) - last > MIN_REFRESH_GAP


async def resolve_johndrop_id(sku: str, allow_refresh: bool = True) -> Optional[str]:
    """Cache lookup; SKU ausente dispara releitura de 'Meus Produtos' (máx. 1x a cada 10 min)."""
    jd = await get_johndrop_id(sku)
    if jd or not allow_refresh:
        return jd
    if _can_refresh_now() or await is_stale():
        await refresh()
        jd = await get_johndrop_id(sku)
    return jd
