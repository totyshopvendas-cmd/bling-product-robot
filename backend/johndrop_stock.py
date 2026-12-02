"""Read one product's current JohnDrop stock and apply it to Bling.

This is deliberately scoped to a single SKU so the enrichment worker does not
need to scrape the entire supplier catalog after every product.
"""
from __future__ import annotations

import re
from typing import Optional

from playwright.async_api import async_playwright

import johndrop_bot
import stock_sync
from robot_service import add_log

LOGIN_URL = "https://app.jonhdrop.com.br/login"
PRODUCTS_URL = "https://app.jonhdrop.com.br/dashboard/product"


def _parse_stock(value: str) -> Optional[int]:
    text = (value or "").strip()
    if not text:
        return None
    # Keep a literal zero as a valid stock value; do not treat it as missing.
    match = re.search(r"-?\d[\d.,]*", text)
    if not match:
        return None
    digits = match.group(0).replace(".", "").replace(",", "")
    try:
        return max(0, int(digits))
    except ValueError:
        return None


async def _read_stock_from_catalog(page, sku: str) -> Optional[int]:
    await page.goto(PRODUCTS_URL, wait_until="networkidle", timeout=60000)
    try:
        changed = await page.evaluate(
            """() => {
                for (const select of document.querySelectorAll('select')) {
                    const option = [...select.options].find(o => o.value === '100' || o.textContent.trim() === '100');
                    if (option) {
                        select.value = option.value;
                        select.dispatchEvent(new Event('change', {bubbles: true}));
                        return true;
                    }
                }
                return false;
            }"""
        )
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
            row_sku = clean.split("\n")[0].strip()
            if row_sku.casefold() == wanted:
                return _parse_stock(await cells[7].inner_text())

        # Click next page only if available and enabled. A missing SKU is not
        # interpreted as zero stock; this prevents accidental stock clearing.
        next_button = None
        for selector in (
            "li.page-item:not(.disabled) a:has-text('Próximo')",
            "li.page-item:not(.disabled) a:has-text('Next')",
            "a.paginate_button.next:not(.disabled)",
            "a[rel='next']:not(.disabled)",
            "button:has-text('Próxima'):not([disabled])",
            f"li.page-item a:has-text('{page_number + 1}')",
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


async def sync_sku_stock(sku: str, raw_description: str = "") -> dict:
    """Fetch one JohnDrop catalog balance and apply it to the Bling SKU."""
    creds = await johndrop_bot.get_johndrop_credentials()
    if not creds or not creds.get("username") or not creds.get("password"):
        return {"ok": False, "reason": "credenciais JohnDrop ausentes"}

    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
                env=johndrop_bot.pw_env(),
            )
            try:
                page = await (await browser.new_context()).new_page()
                await page.goto(LOGIN_URL, wait_until="networkidle", timeout=60000)
                await page.fill('input[type="email"], input[name="email"]', creds["username"])
                await page.fill('input[type="password"], input[name="password"]', creds["password"])
                async with page.expect_navigation(wait_until="networkidle", timeout=60000):
                    await page.click('button[type="submit"]')
                if "login" in page.url.lower():
                    return {"ok": False, "reason": "login JohnDrop falhou"}
                quantity = await _read_stock_from_catalog(page, sku)
            finally:
                await browser.close()
    except Exception as exc:
        await add_log("warning", f"Estoque JohnDrop {sku}: leitura falhou: {str(exc)[:160]}")
        return {"ok": False, "reason": f"leitura JohnDrop: {str(exc)[:160]}"}

    if quantity is None:
        return {"ok": False, "reason": "SKU/estoque não encontrado em Meus Produtos"}

    # Preserve the source text for variation quantity parsing. The enrichment
    # service normally persists it already; this fallback covers manual queue
    # entries without a product_raw record.
    if raw_description:
        await stock_sync.db.product_raw.update_one(
            {"sku": sku},
            {"$set": {"sku": sku, "raw_description": raw_description}},
            upsert=True,
        )
    report = await stock_sync.sync_one_sku({
        "sku": sku,
        "stock": quantity,
        "source": "enrichment",
    })
    if report.get("stock_applied"):
        await add_log("success", f"Estoque JohnDrop→Bling atualizado para {sku}: {quantity}")
        return {"ok": True, "stock": quantity, "report": report}
    return {"ok": False, "stock": quantity, "reason": report.get("error") or "Bling não confirmou aplicação do estoque", "report": report}
