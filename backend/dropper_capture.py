"""Refresh known product detail pages; never click Anunciar/publish."""
import ipaddress
import socket
from urllib.parse import urlparse
import httpx


async def verify_image(url: str) -> bool:
    import asyncio
    current = url
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            for _ in range(4):
                parsed = urlparse(current)
                # Only supplier-controlled hosts: DNS cannot be redirected by an arbitrary submitted URL.
                trusted_host = bool(parsed.hostname and (parsed.hostname.endswith(".public.blob.vercel-storage.com") or parsed.hostname.endswith(".dropping.com.br")))
                if not trusted_host or parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443) or not parsed.hostname:
                    return False
                addresses = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
                if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
                    return False
                async with client.stream("GET", current) as response:
                    if response.is_redirect:
                        from urllib.parse import urljoin
                        current = urljoin(current, response.headers.get("location", ""))
                        continue
                    if response.status_code != 200 or not response.headers.get("content-type", "").lower().startswith("image/"):
                        return False
                    async for data in response.aiter_bytes():
                        return bool(data)
            return False
    except Exception:
        return False


async def refresh_products(products: list[dict], state) -> list[dict]:
    import dropper_bot as bot
    from johndrop_bot import _find_chromium_binary
    from playwright.async_api import async_playwright
    await bot._ensure_chromium_installed()
    refreshed = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=_find_chromium_binary(), args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = await browser.new_page()
        try:
            if not await bot._login(page):
                raise RuntimeError("Não foi possível atualizar os dados no Dropper; nenhum estoque será presumido.")
            for product in products:
                if state.stop_flag:
                    break
                state.current = f"Atualizando fonte: {product['sku']}"
                url = product.get("source_url") or ""
                host = urlparse(url).hostname or ""
                if urlparse(url).scheme != "https" or not host.endswith(".dropping.com.br") or "/cliente/produtos/" not in urlparse(url).path:
                    refreshed.append({**product, "capture_error": "Página de produto Dropper não confirmada."})
                    continue
                try:
                    await page.goto(url, wait_until="networkidle", timeout=60000)
                    await page.locator("h1").wait_for(timeout=15000)
                    fresh = await bot._collect_detail_product(page)
                    if not fresh or fresh["sku"] != product["sku"]:
                        raise ValueError("SKU da página não corresponde ao produto selecionado.")
                    fresh["source_refreshed"] = True
                    await bot._save_products([fresh])
                    refreshed.append(fresh)
                except Exception:
                    refreshed.append({**product, "capture_error": "Falha ao reler o produto Dropper; nenhuma correção foi aplicada."})
        finally:
            await browser.close()
    return refreshed