"""Read one product's current JohnDrop stock and apply it to Bling safely."""
from __future__ import annotations

import re
from typing import Optional

from playwright.async_api import async_playwright

import bling_service
import johndrop_bot
import johndrop_export
import stock_sync
from bling_enrichment import _parse_variations, _parse_variation_quantities
from bling_variations import _get_default_deposito_id
from robot_service import add_log

LOGIN_URL = "https://app.jonhdrop.com.br/login"
PRODUCTS_URL = johndrop_export.PRODUCTS_URL


def _parse_stock(value: str) -> Optional[int]:
    text = (value or "").strip()
    if not text:
        return None
    match = re.search(r"-?\d[\d.,]*", text)
    if not match:
        return None
    try:
        return max(0, int(match.group(0).replace(".", "").replace(",", "")))
    except ValueError:
        return None


async def _read_stock_from_catalog(page, sku: str) -> Optional[int]:
    await johndrop_export._goto(page, PRODUCTS_URL, await johndrop_bot.get_johndrop_credentials())
    try:
        changed = await page.evaluate(johndrop_export._SET_PAGE_SIZE_JS, "100")
        if changed:
            await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    wanted = sku.strip().casefold()
    for page_number in range(1, 61):
        try:
            await page.wait_for_selector("table tbody tr", timeout=15000)
        except Exception:
            return None
        for row in await page.query_selector_all("table tbody tr"):
            cells = await row.query_selector_all("td")
            if len(cells) < 8:
                continue
            sku_text = (await cells[5].inner_text() or "").strip()
            clean = re.split(r"\s*Cat[áa]logo\s*:", sku_text, maxsplit=1, flags=re.IGNORECASE)[0]
            if clean.split("\n")[0].strip().casefold() == wanted:
                return _parse_stock(await cells[7].inner_text())
        next_button = None
        for selector in (
            "li.page-item:not(.disabled) a:has-text('Próximo')",
            "li.page-item:not(.disabled) a:has-text('Next')",
            "a.paginate_button.next:not(.disabled)", "a[rel='next']:not(.disabled)",
            "button:has-text('Próxima'):not([disabled])", f"li.page-item a:has-text('{page_number + 1}')",
        ):
            try:
                next_button = await page.query_selector(selector)
                if next_button:
                    break
            except Exception:
                continue
        if not next_button:
            return None
        await next_button.click()
        await page.wait_for_load_state("networkidle", timeout=15000)
    return None


async def _post_balance(product_id: int, qty: int, description: str) -> bool:
    depot_id = await _get_default_deposito_id()
    if not depot_id:
        return False
    try:
        response = await bling_service.bling_request("POST", "/estoques", json={
            "produto": {"id": product_id}, "deposito": {"id": depot_id},
            "operacao": "B", "quantidade": max(0, int(qty)), "observacoes": description,
        })
        return response.status_code < 400
    except Exception:
        return False


def _variation_name(child: dict) -> str:
    label = ((child.get("variacao") or {}).get("nome") or "").split(":", 1)[-1].strip()
    if label:
        return label
    name = (child.get("nome") or "").strip()
    return name.split(" - ")[-1].split(" — ")[-1].strip()


async def _apply_stock(product: dict, quantity: int, raw_description: str) -> dict:
    sku = (product.get("codigo") or "").strip()
    if product.get("formato") != "V":
        ok = await _post_balance(product.get("id"), quantity, "Sync JohnDrop → estoque atualizado")
        return {"ok": ok, "stock": quantity, "formato": product.get("formato")}

    children = product.get("variacoes") or []
    if not children:
        return {"ok": False, "reason": "produto variável sem variações carregadas"}
    names = _parse_variations(raw_description or "") or []
    explicit = _parse_variation_quantities(raw_description or "", names) if names else {}
    normalized_children = {}
    for child in children:
        name = _variation_name(child)
        normalized_children[stock_sync._norm(name)] = child
    mapped = [(name, normalized_children.get(stock_sync._norm(name))) for name in names]
    mapped = [(name, child) for name, child in mapped if child and child.get("id")]
    if not mapped:
        mapped = [(_variation_name(child) or f"child_{child.get('id')}", child) for child in children if child.get("id")]
        explicit = {}
    if not mapped:
        return {"ok": False, "reason": "não foi possível mapear IDs das variações"}

    plan = stock_sync._distribute_among_variations(quantity, [name for name, _ in mapped], explicit)
    applied = {}
    for name, child in mapped:
        if not await _post_balance(child["id"], plan[name], f"Sync JohnDrop → variação {name}"):
            return {"ok": False, "reason": f"Bling rejeitou estoque da variação {name}", "distribution": applied}
        applied[name] = plan[name]
    # Only zero parent after every child update has been acknowledged. Balance
    # operations are absolute/idempotent, so retries safely repeat child writes.
    if not await _post_balance(product.get("id"), 0, "Sync JohnDrop — pai zerado (estoque nas variações)"):
        return {"ok": False, "reason": "Bling não confirmou zerar estoque do produto pai", "distribution": applied}
    return {"ok": True, "stock": quantity, "distribution": applied, "sku": sku}


async def sync_sku_stock(sku: str, raw_description: str = "") -> dict:
    """Scrape one JohnDrop SKU and apply only acknowledged stock balances."""
    creds = await johndrop_bot.get_johndrop_credentials()
    if not creds or not creds.get("username") or not creds.get("password"):
        return {"ok": False, "reason": "credenciais JohnDrop ausentes"}
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"], env=johndrop_bot.pw_env())
            try:
                page = await (await browser.new_context()).new_page()
                await johndrop_export._login(page, creds["username"], creds["password"])
                quantity = await _read_stock_from_catalog(page, sku)
            finally:
                await browser.close()
    except Exception as exc:
        await add_log("warning", f"Estoque JohnDrop {sku}: leitura falhou: {str(exc)[:160]}")
        return {"ok": False, "reason": f"leitura JohnDrop: {str(exc)[:160]}"}
    if quantity is None:
        return {"ok": False, "reason": "SKU/estoque não encontrado em Meus Produtos"}

    if raw_description:
        await stock_sync.db.product_raw.update_one({"sku": sku},
            {"$set": {"sku": sku, "raw_description": raw_description}}, upsert=True)
    product = await stock_sync._find_bling_product(sku)
    if not product:
        return {"ok": False, "stock": quantity, "reason": "SKU não encontrado no Bling"}
    result = await _apply_stock(product, quantity, raw_description)
    if result.get("ok"):
        await add_log("success", f"Estoque JohnDrop→Bling atualizado para {sku}: {quantity}")
        return {"ok": True, "stock": quantity, "report": result}
    return {"ok": False, "stock": quantity, "reason": result.get("reason") or "Bling não confirmou estoque", "report": result}
