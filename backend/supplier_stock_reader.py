"""JohnDrop catalog reader for reports only. No registration or stock mutation."""
import re
from urllib.parse import urljoin, urlsplit

from audit_bling_reads import now, ReadError
from chromium_runtime import launch_chromium
from johndrop_bot import get_johndrop_credentials, _login_johndrop
from stock_sync_bot import JOHNDROP_PRODUCTS_URL


def parse_stock(text):
    value = (text or "").strip().lower()
    if value in {"esgotado", "sem estoque", "indisponível"}:
        return 0
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})*|\d+", value):
        return int(value.replace(".", ""))
    return None


async def read_table(page):
    headers = await page.locator("table thead th").all_inner_texts()
    names = [h.strip().casefold() for h in headers]
    if "sku" not in names or "estoque" not in names:
        raise ReadError("Colunas SKU/Estoque da JohnDrop não reconhecidas; nenhum zero foi presumido.")
    rows = await page.locator("table tbody tr").evaluate_all("rows => rows.map(r => [...r.querySelectorAll('td')].map(c => c.innerText))")
    result = []
    for cells in rows:
        if len(cells) < len(headers):
            if len(rows) == 1 and re.search(r"nenhum|sem registro|no data", " ".join(cells), re.I):
                continue
            raise ReadError("Linha incompleta no catálogo JohnDrop; leitura não confirmada.")
        sku = re.split(r"Cat[áa]logo\s*:|\n", cells[names.index("sku")], flags=re.I)[0].strip()
        if not sku:
            raise ReadError("SKU ausente em uma linha da JohnDrop.")
        result.append({"sku": sku, "name": cells[names.index("nome")][:160] if "nome" in names else "",
                       "supplier_stock": parse_stock(cells[names.index("estoque")]), "supplier_observed_at": now()})
    return result


async def collect_stock_snapshot(progress):
    from playwright.async_api import async_playwright
    creds = await get_johndrop_credentials()
    if not creds or not creds.get("username") or not creds.get("password"):
        raise ReadError("Acesso JohnDrop não configurado.")
    items, visited, complete = {}, set(), False
    async with async_playwright() as pw:
        browser = await launch_chromium(pw, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            page = await browser.new_page()
            if not await _login_johndrop(page, creds["username"], creds["password"]):
                raise ReadError("Login JohnDrop não confirmado.")
            target = JOHNDROP_PRODUCTS_URL
            for index in range(1, 101):
                if target in visited:
                    break
                visited.add(target)
                await page.goto(target, wait_until="domcontentloaded", timeout=45000)
                if "/login" in urlsplit(page.url).path:
                    raise ReadError("Sessão JohnDrop expirou durante a consulta.")
                await page.wait_for_selector("table tbody tr", timeout=20000)
                for item in await read_table(page):
                    key = item["sku"].casefold()
                    if key in items and items[key]["supplier_stock"] != item["supplier_stock"]:
                        item["supplier_stock"] = None
                        item["reason"] = "Leituras diferentes para o mesmo SKU na JohnDrop."
                    items[key] = item
                await progress(f"JohnDrop: página {index} · {len(items)} SKUs lidos")
                next_page = page.locator("a[rel='next'], li.page-item:not(.disabled) a:has-text('Próximo'), li.page-item:not(.disabled) a:has-text('Next')").first
                if not await next_page.count():
                    # A disabled next link is the usual Laravel last-page marker.
                    complete = True
                    break
                href = await next_page.get_attribute("href")
                if not href or href.startswith("#"):
                    break
                target = urljoin(page.url, href)
                if urlsplit(target).netloc != urlsplit(JOHNDROP_PRODUCTS_URL).netloc:
                    break
        except ReadError:
            raise
        except Exception:
            raise ReadError("Não foi possível concluir a leitura JohnDrop. Estoque não confirmado.") from None
        finally:
            await browser.close()
    return {"items": list(items.values()), "complete": complete, "pages": len(visited)}