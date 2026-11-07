"""Dropper supplier robot (isolated from JohnDrop).

Phase 1: authenticate with Dropper, discover up to N products from the portal,
normalize them to the TotyShop supplier schema, save them in Mongo and prepare
safe Bling actions. JohnDrop code paths are intentionally untouched.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urljoin
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import bling_enrichment
import bling_service
from db import db
from johndrop_bot import _ensure_chromium_installed, _find_chromium_binary, chromium_status
from pricing_service import lookup_price
from robot_service import add_log
from robot_variations import build_variation_plan, apply_variation_plan
from dropper_facts import extract_facts, detector_text
from title_cleaner import clean_title


DROPPER_LOGIN_URL = "https://dropper.dropping.com.br/login"
DROPPER_DASHBOARD_URL = "https://dropper.dropping.com.br/cliente/dashboard"
DROPPER_SUPPLIER_NAME = "DROPPER / DROPPING"
COLLECTION = "dropper_products"

router = APIRouter(prefix="/dropper", tags=["dropper"])


class DropperRunRequest(BaseModel):
    max_products: int = Field(default=5, ge=1, le=20)
    dry_run: bool = True
    skus: list[str] = Field(default_factory=list, max_length=20)
    repair_only: bool = False


class DropperState:
    def __init__(self):
        self.state = "idle"
        self.current = None
        self.processed = 0
        self.success = 0
        self.failed = 0
        self.message = None
        self.started_at = None
        self.finished_at = None
        self.last_action = None
        self.last_preview = []
        self.run_id = None
        self.task: Optional[asyncio.Task] = None
        self.stop_flag = False

    def reset(self, action: str):
        self.state = "running"
        self.current = None
        self.processed = 0
        self.success = 0
        self.failed = 0
        self.message = None
        self.started_at = datetime.now(timezone.utc)
        self.finished_at = None
        self.last_action = action
        self.stop_flag = False
        self.last_preview = []
        self.run_id = None

    def finish(self):
        if self.state == "running":
            self.state = "idle"
        self.finished_at = datetime.now(timezone.utc)

    def to_dict(self):
        return {
            "state": self.state,
            "current": self.current,
            "processed": self.processed,
            "success": self.success,
            "failed": self.failed,
            "message": self.message,
            "last_action": self.last_action,
            "last_preview": self.last_preview,
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


dropper_state = DropperState()


def _creds_status() -> dict:
    return {
        "username_set": bool(os.environ.get("DROPPER_USERNAME")),
        "password_set": bool(os.environ.get("DROPPER_PASSWORD")),
    }


def _get_creds() -> tuple[str, str]:
    username = os.environ.get("DROPPER_USERNAME")
    password = os.environ.get("DROPPER_PASSWORD")
    if not username or not password:
        raise RuntimeError("Credenciais Dropper não configuradas")
    return username, password


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _parse_number(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("R$", "").replace(" ", "")
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    text = re.sub(r"[^0-9.\-]", "", text)
    try:
        return float(text)
    except Exception:
        return None


def _first(d: dict, keys: list[str]):
    for key in keys:
        if key in d and d.get(key) not in (None, ""):
            return d.get(key)
    return None


def _walk_json(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk_json(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk_json(item)


def _image_list(node: dict) -> list[str]:
    out = []
    for key in ("images", "imagens", "photos", "fotos", "gallery", "media"):
        val = node.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.startswith("http"):
                    out.append(item)
                elif isinstance(item, dict):
                    url = _first(item, ["url", "src", "link", "path", "image", "imagem"])
                    if isinstance(url, str) and url.startswith("http"):
                        out.append(url)
        elif isinstance(val, str) and val.startswith("http"):
            out.append(val)
    for key in ("image", "imagem", "thumbnail", "thumb", "photo", "foto"):
        val = node.get(key)
        if isinstance(val, str) and val.startswith("http"):
            out.append(val)
    seen = set()
    clean = []
    for u in out:
        if re.search(r"/(?:brands|mascote|icons?|avatars?)/|/(?:logo|avatar|app-\d+)(?:[._/-]|\?)", u, re.IGNORECASE):
            continue
        if u not in seen:
            clean.append(u)
            seen.add(u)
    return clean[:12]


def _extract_variations_from_text(text: str) -> list[str]:
    try:
        return bling_enrichment._parse_variations(text or "")
    except Exception:
        return []


def _extract_dropper_variation_options(text: str) -> tuple[list[str], dict]:
    """Extract explicit Dropper child variation section.

    Example: "ROSA — SKU ProdDP2024 141 un AZUL — SKU ProdDP2025 144 un".
    """
    if not text or "variações inclusas" not in text.lower():
        return [], {}
    start = re.search(r"varia[cç][õo]es\s+inclusas\s*:", text, re.IGNORECASE)
    section = text[start.end():] if start else text
    section = re.split(r"\b(?:Anunciar|DESCRI[ÇC][ÃA]O)\b", section, flags=re.IGNORECASE)[0]
    matches = re.findall(
        r"(?:^|\s)([A-Za-zÀ-ÿ ]{2,32}?)\s+[—–-]\s+SKU\s+ProdDP\d+\s+(\d+)\s+un",
        section,
        flags=re.IGNORECASE,
    )
    variations, qty = [], {}
    for name, amount in matches:
        clean = re.sub(r"\s+", " ", name).strip(" -—–:")
        clean = re.sub(r"^(?:un|\d+\s*un)\s+", "", clean, flags=re.IGNORECASE).strip()
        if not clean or bling_enrichment._is_sku_like_variation(clean):
            continue
        clean = " ".join(w.capitalize() for w in clean.split())
        if clean not in variations:
            variations.append(clean)
            qty[clean] = int(amount)
    return variations[:20], qty


def _normalize_product(node: dict, source_url: str = "") -> Optional[dict]:
    title = _first(node, ["title", "titulo", "name", "nome", "product_name", "descricao", "description"])
    sku = _first(node, ["sku", "codigo", "code", "referencia", "reference", "idProduto", "id", "product_id"])
    if not title or len(str(title)) < 4:
        return None
    title = _norm_text(title)
    low_source = (source_url or "").lower()
    low_title = title.lower()
    if any(block in low_source for block in ["auth/session", "auth/providers", "notificacoes"]):
        return None
    if any(block in low_title for block in ["credenciais", "bora destravar", "você ainda não tem produtos", "foto sku produto estoque"]):
        return None
    description = _first(node, ["description", "descricao", "descricaoCompleta", "details", "detalhes"]) or title
    description = re.sub(r"[ \t]+", " ", str(description)).strip()
    cost = _parse_number(_first(node, ["cost", "custo", "preco_custo", "precoCusto", "price_cost"]))
    price = _parse_number(_first(node, ["price", "preco", "valor", "sale_price", "precoVenda"]))
    stock = _parse_number(_first(node, ["stock", "estoque", "quantity", "quantidade", "saldo"]))
    supplier_id = _first(node, ["id", "product_id", "idProduto", "external_id", "uuid"])
    if not sku:
        code_match = re.search(r"\b[A-Z]{1,6}[- ]?\d{2,6}[A-Z0-9-]*\b", title.upper())
        sku = code_match.group(0).replace(" ", "-") if code_match else f"DROP-{str(supplier_id or uuid.uuid4())[:8]}"
    if str(sku).strip().upper() in {"PRODUTO", "CREDENTIALS", "LOGIN", "DASHBOARD"}:
        return None
    # Avoid treating dashboard/session rows as products. A real product must have
    # at least one commercial signal besides a title.
    if not any([cost, price, stock, _image_list(node), re.search(r"\b(SKU|C[oó]digo|Estoque|R\$)\b", str(description), re.I)]):
        return None
    raw_text = f"{title}\n\n{description}"
    facts = extract_facts(description)
    plan = build_variation_plan(detector_text({"raw_description": description, "facts": facts}), title)
    variations = [e["value"] for e in plan["entries"]] if plan["status"] == "ready" else []
    qty = {e["value"]: e["stock"] for e in plan["entries"] if e["stock"] is not None and e["value"] in variations}
    return {
        "source": "dropper",
        "sku": str(sku).strip().upper().replace(" ", "-"),
        "dropper_id": str(supplier_id or ""),
        "raw_title": title,
        "raw_description": description,
        "cost": cost,
        "price": price,
        "stock": facts["stock"] if facts["stock"] is not None else int(stock) if stock is not None else None,
        "facts": facts,
        "images": _image_list(node),
        "variations": variations,
        "variation_quantities": qty,
        "variation_plan": plan,
        "source_url": source_url,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _dedupe(products: list[dict], limit: int) -> list[dict]:
    out, seen = [], set()
    for product in products:
        key = (product.get("sku") or product.get("raw_title") or "").upper()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(product)
        if len(out) >= limit:
            break
    return out


async def _login(page) -> bool:
    username, password = _get_creds()
    await add_log("info", "Dropper: abrindo login...")
    await page.goto(DROPPER_DASHBOARD_URL, wait_until="domcontentloaded", timeout=60000)
    # The portal can redirect client-side after DOMContentLoaded. Wait for a
    # real form or authenticated navigation before deciding whether to submit.
    try:
        await page.locator('input[type="email"], a[href*="/cliente/produtos"]').first.wait_for(state="visible", timeout=20000)
        # Server-rendered inputs can appear before the portal's event handlers
        # are ready. Wait for its own scripts/initial requests, without resubmitting.
        await page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        await add_log("warning", "Dropper: formulário ou navegação autenticada não ficaram disponíveis no prazo.")
        return False
    if "login" in page.url.lower() or await page.locator('input[type="email"]').is_visible():
        await page.fill('input[type="email"], input[placeholder*="E-mail"], input[placeholder*="Email"]', username)
        await page.fill('input[type="password"], input[placeholder*="Senha"]', password)
        await page.click('button[type="submit"], button:has-text("Entrar")')
        try:
            await page.wait_for_url(lambda url: "login" not in url.lower(), timeout=45000)
        except Exception:
            # Do not retry credential submission or log form/session contents.
            await add_log("warning", "Dropper: formulário enviado, mas redirecionamento não confirmado no prazo. Sem nova tentativa automática.")
            return False
    await page.wait_for_timeout(2500)
    parsed = urlparse(page.url)
    ok = bool(parsed.hostname and parsed.hostname.endswith(".dropping.com.br") and parsed.path.startswith("/cliente/"))
    await add_log("success" if ok else "error", "Dropper: login OK" if ok else "Dropper: login falhou")
    return ok


async def _collect_dom_products(page, limit: int) -> list[dict]:
    rows = await page.evaluate(
        """
        () => {
          const out = [];
          const nodes = Array.from(document.querySelectorAll('tr, article, li, [class*=card], [class*=product], [class*=produto]')).slice(0, 800);
          for (const node of nodes) {
            const text = (node.innerText || '').trim();
            if (!text || text.length < 20 || text.length > 1800) continue;
            if (!/(R\$|estoque|sku|c[oó]digo|comprar|produto|pre[çc]o)/i.test(text)) continue;
            const imgs = Array.from(node.querySelectorAll('img')).map(i => i.currentSrc || i.src).filter(Boolean);
            const href = node.querySelector('a[href]')?.href || location.href;
            out.push({ text, images: imgs, url: href });
          }
          return out.slice(0, 80);
        }
        """
    )
    products = []
    for row in rows:
        lines = [_norm_text(x) for x in (row.get("text") or "").split("\n") if _norm_text(x)]
        title = next((x for x in lines if len(x) >= 6 and not re.search(r"^(R\$|Estoque|SKU|Código)", x, re.I)), "")
        sku_match = re.search(r"(?:SKU|C[oó]digo|Ref\.?)[\s:]*([A-Z0-9-]{3,})", row.get("text") or "", re.I)
        price_match = re.search(r"R\$\s*([0-9.]+,[0-9]{2})", row.get("text") or "")
        stock_match = re.search(r"(?:estoque|quantidade|saldo)[\s:]*([0-9]+)", row.get("text") or "", re.I)
        node = {
            "title": title,
            "sku": sku_match.group(1) if sku_match else None,
            "description": row.get("text") or "",
            "price": price_match.group(1) if price_match else None,
            "stock": stock_match.group(1) if stock_match else None,
            "images": row.get("images") or [],
            "url": row.get("url") or "",
        }
        product = _normalize_product(node, row.get("url") or page.url)
        if product:
            products.append(product)
    return _dedupe(products, limit)


async def _collect_product_links(page, limit: int) -> list[dict]:
    links = await page.evaluate(
        """
        () => Array.from(document.querySelectorAll('a[href]'))
          .map(a => ({href:a.href, text:(a.innerText||'').trim()}))
          .filter(x => /\/cliente\/produtos\//.test(x.href))
          .sort((a,b) => ((/R\$|estoque|unidades/i.test(b.text)?1:0) - (/R\$|estoque|unidades/i.test(a.text)?1:0)))
        """
    )
    out, seen = [], set()
    for item in links or []:
        href = item.get("href")
        if href not in seen:
            out.append(item)
            seen.add(href)
        if len(out) >= limit:
            break
    return out


async def _collect_detail_product(page, card_text: str = "") -> Optional[dict]:
    data = await page.evaluate(
        """
        () => {
          const q = (sel) => document.querySelector(sel)?.innerText?.trim() || '';
          const text = document.body.innerText || '';
          const title = q('h1') || q('h2') || Array.from(document.querySelectorAll('main [class], section [class], div [class]'))
            .map(e => (e.innerText || '').trim())
            .find(t => t && t.length > 12 && t.length < 180 && !/Carteira|Dashboard|Produtos|Plano grátis/i.test(t)) || '';
          const imgs = Array.from(document.querySelectorAll('img'))
            .map(i => i.currentSrc || i.src)
            .filter(Boolean)
            .filter(src => !/\/(brands|mascote|icons?|avatars?)\/|\/(logo|avatar|app-\d+)[.?/-]/i.test(src));
          const bgImgs = Array.from(document.querySelectorAll('*')).map(e => getComputedStyle(e).backgroundImage || '')
            .map(v => (v.match(/url\(["']?(.*?)["']?\)/)||[])[1])
            .filter(Boolean)
            .filter(src => !/\/(brands|mascote|icons?|avatars?)\/|\/(logo|avatar|app-\d+)[.?/-]/i.test(src));
          return {title, text, images: Array.from(new Set([...imgs, ...bgImgs])).slice(0, 12), url: location.href};
        }
        """
    )
    text = data.get("text") or ""
    combined_text = f"{card_text}\n{text}"
    lines = [_norm_text(x) for x in text.split("\n") if _norm_text(x)]
    price_matches = re.findall(r"R\$\s*([0-9.]+,[0-9]{2})", combined_text)
    labelled_cost = re.search(r"(?:SEU\s+CUSTO\s+DE\s+COMPRA|PRE[CÇ]O\s+DE\s+CUSTO)\s*:?\s*R\$\s*([0-9.]+,[0-9]{2})", text, re.I)
    # Card price is usable only when it belongs to this product. Never use wallet/shipping currency.
    card_prices = re.findall(r"R\$\s*([0-9.]+,[0-9]{2})", card_text)
    cost = labelled_cost.group(1) if labelled_cost else card_prices[0] if len(card_prices) == 1 else None
    stock_match = re.search(r"(?:Últimas?|ultimas?)\s+(\d+)\s+unidades?|([0-9]+)\s+em\s+estoque", combined_text, re.IGNORECASE)
    sku_match = re.search(r"\bProdDP\d+\b", combined_text, re.IGNORECASE) or re.search(r"(?:SKU|C[oó]digo|Ref\.?)[\s:]*([A-Z0-9-]{3,})", combined_text, re.IGNORECASE)
    title = data.get("title") or ""
    if not title or len(title) < 8:
        title = next((l for l in lines if len(l) > 10 and not re.search(r"Carteira|Dashboard|Produtos|Plano grátis|R\$", l, re.I)), "")
    stock = None
    if stock_match:
        stock = int(stock_match.group(1) or stock_match.group(2) or 0)
    sku = sku_match.group(0) if sku_match and sku_match.group(0).lower().startswith("proddp") else (sku_match.group(1) if sku_match else "")
    node = {
        "title": title,
        "sku": sku,
        "description": combined_text,
        "price": cost,
        "cost": cost,
        "stock": stock,
        "images": data.get("images") or [],
        "url": data.get("url"),
        "id": (data.get("url") or "").rstrip("/").split("/")[-1],
    }
    return _normalize_product(node, data.get("url") or page.url)


async def _scrape_dropper_products(limit: int = 5) -> list[dict]:
    await _ensure_chromium_installed()
    from playwright.async_api import async_playwright

    captured_json: list = []

    async def on_response(resp):
        try:
            ctype = (resp.headers.get("content-type") or "").lower()
            url = resp.url.lower()
            if "json" not in ctype and not any(k in url for k in ["product", "produto", "catalog", "estoque"]):
                return
            data = await resp.json()
            captured_json.append((resp.url, data))
        except Exception:
            return

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=_find_chromium_binary(), args=["--no-sandbox", "--disable-dev-shm-usage"])
        context = await browser.new_context(viewport={"width": 1366, "height": 900})
        page = await context.new_page()
        page.on("response", on_response)
        try:
            if not await _login(page):
                raise RuntimeError("login Dropper falhou")
            candidates = [DROPPER_DASHBOARD_URL]
            try:
                anchors = await page.evaluate(
                    """() => Array.from(document.querySelectorAll('a[href]'))
                    .filter(a => /produto|catalog|shop|loja|estoque/i.test(a.innerText + ' ' + a.href))
                    .map(a => a.href).slice(0, 20)"""
                )
                candidates.extend(anchors or [])
            except Exception:
                pass
            for path in [
                "/cliente/produtos", "/cliente/produto", "/cliente/catalogo", "/cliente/catalog",
                "/cliente/loja", "/cliente/shop", "/cliente/servicos/produtos", "/cliente/produtos-disponiveis",
                "/cliente/marketplace", "/cliente/fornecedores", "/cliente/estoque",
            ]:
                candidates.append(urljoin(DROPPER_DASHBOARD_URL, path))
            products: list[dict] = []
            for url in list(dict.fromkeys(candidates))[:25]:
                if dropper_state.stop_flag:
                    break
                try:
                    dropper_state.current = f"Lendo {url.split('/cliente/')[-1] or 'dashboard'}"
                    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    await page.wait_for_timeout(2500)
                    for link_item in await _collect_product_links(page, limit * 3):
                        if len(_dedupe(products, limit)) >= limit:
                            break
                        product_url = link_item.get("href")
                        try:
                            await page.goto(product_url, wait_until="domcontentloaded", timeout=45000)
                            await page.wait_for_timeout(1500)
                            detail = await _collect_detail_product(page, link_item.get("text") or "")
                            if detail:
                                products.append(detail)
                        except Exception as e:
                            await add_log("warning", f"Dropper: falha no detalhe {product_url}: {str(e)[:100]}")
                    products.extend(await _collect_dom_products(page, limit * 2))
                    for source_url, data in captured_json:
                        for node in _walk_json(data):
                            product = _normalize_product(node, source_url)
                            if product:
                                products.append(product)
                    products = _dedupe(products, limit)
                    if len(products) >= limit:
                        break
                except Exception as e:
                    await add_log("warning", f"Dropper: falha ao ler {url}: {str(e)[:120]}")
            return products[:limit]
        finally:
            await browser.close()


async def _save_products(products: list[dict]) -> int:
    count = 0
    for product in products:
        sku = product.get("sku")
        if not sku:
            continue
        await db[COLLECTION].update_one({"sku": sku}, {"$set": product}, upsert=True)
        await db.product_raw.update_one(
            {"sku": sku, "source": "dropper"},
            {"$set": {
                "source": "dropper",
                "sku": sku,
                "raw_title": product.get("raw_title"),
                "raw_description": product.get("raw_description"),
                "dropper_id": product.get("dropper_id"),
                "cost": product.get("cost"),
                "images": product.get("images") or [],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }},
            upsert=True,
        )
        count += 1
    return count


async def scrape_and_save(limit: int = 5) -> dict:
    products = await _scrape_dropper_products(limit)
    saved = await _save_products(products)
    await add_log("success" if saved else "warning", f"Dropper: {saved} produto(s) capturados para validação")
    return {"ok": bool(saved), "saved": saved, "products": products}


async def ensure_dropper_supplier() -> dict:
    r = await bling_service.bling_request("GET", "/contatos", params={"pesquisa": "DROPPER", "limite": 20})
    if r.status_code >= 400:
        raise RuntimeError("Não foi possível conferir fornecedor Dropper; contato não será duplicado.")
    if r.status_code < 400:
        for item in (r.json() or {}).get("data") or []:
            if "DROPPER" in (item.get("nome") or "").upper() or "DROPPING" in (item.get("nome") or "").upper():
                return {"ok": True, "id": item.get("id"), "status": "exists", "name": item.get("nome")}
    body = {"nome": DROPPER_SUPPLIER_NAME, "tipo": "J", "situacao": "A"}
    r = await bling_service.bling_request("POST", "/contatos", json=body, retry_mutations=False)
    if r.status_code >= 400:
        raise RuntimeError(f"Bling fornecedor Dropper HTTP {r.status_code}: {r.text[:200]}")
    data = (r.json() or {}).get("data") or {}
    await add_log("success", f"Fornecedor Dropper criado/localizado no Bling: {data.get('id')}")
    return {"ok": True, "id": data.get("id"), "status": "created", "name": DROPPER_SUPPLIER_NAME}


async def _bling_product_exists(sku: str) -> Optional[dict]:
    r = await bling_service.bling_request("GET", "/produtos", params={"codigos[]": sku, "limite": 100})
    if r.status_code >= 400:
        raise RuntimeError(f"Bling HTTP {r.status_code}: não foi possível conferir SKU; cadastro interrompido.")
    matches = [item for item in (r.json() or {}).get("data") or [] if (item.get("codigo") or "").strip().upper() == sku.upper()]
    if len(matches) > 1:
        raise RuntimeError("SKU duplicado no Bling; correção interrompida para revisão.")
    return matches[0] if matches else None


async def _link_dropper_supplier(product_id: int, product: dict, supplier_id: Optional[int]) -> str:
    if not supplier_id:
        return "no_supplier"
    r = await bling_service.bling_request("GET", "/produtos/fornecedores", params={"idProduto": product_id, "limite": 100})
    if r.status_code >= 400:
        return f"error:{r.status_code}"
    links = (r.json() or {}).get("data") or [] if r.status_code < 400 else []
    existing = next((l for l in links if (l.get("fornecedor") or {}).get("id") == supplier_id), None)
    body = {
        "produto": {"id": product_id},
        "fornecedor": {"id": supplier_id},
        "descricao": (product.get("raw_title") or product.get("sku") or "")[:120],
        "codigo": str(product.get("dropper_id") or product.get("sku") or ""),
        "padrao": True,
        "garantia": 0,
    }
    if product.get("cost"):
        body["precoCusto"] = round(float(product["cost"]), 2)
        body["precoCompra"] = round(float(product["cost"]), 2)
    action = "updated" if existing else "created"
    if existing:
        r = await bling_service.bling_request("PUT", f"/produtos/fornecedores/{existing['id']}", json=body, retry_mutations=False)
    else:
        r = await bling_service.bling_request("POST", "/produtos/fornecedores", json=body, retry_mutations=False)
    if r.status_code >= 400:
        return f"error:{r.status_code}"
    try:
        checked = await bling_service.bling_request("GET", "/produtos/fornecedores", params={"idProduto": product_id, "limite": 100})
        if checked.status_code >= 400:
            return "error:verification"
        verified = next((l for l in checked.json().get("data", []) if (l.get("fornecedor") or {}).get("id") == supplier_id and (l.get("produto") or {}).get("id") == product_id), None)
        if not verified or str(verified.get("codigo")) != body["codigo"] or verified.get("padrao") is not True:
            return "error:verification"
        for key in ("precoCusto", "precoCompra"):
            if key in body and float(verified.get(key) or 0) != body[key]:
                return "error:verification"
        return action
    except Exception:
        return "error:verification"


async def prepare_or_create_bling_products(limit: int = 5, dry_run: bool = True) -> dict:
    from dropper_pipeline import run_pipeline
    return await run_pipeline(limit, dry_run)


async def _run_scrape(limit: int):
    dropper_state.reset("scrape")
    try:
        res = await scrape_and_save(limit)
        dropper_state.success = res.get("saved", 0)
        dropper_state.processed = res.get("saved", 0)
        if not res.get("saved"):
            dropper_state.state = "error"
            dropper_state.message = "Nenhum produto Dropper encontrado; layout pode exigir ajuste"
    except Exception as e:
        dropper_state.state = "error"
        dropper_state.message = str(e)[:220]
        await add_log("error", f"Dropper scrape falhou: {str(e)[:180]}")
    finally:
        dropper_state.finish()


async def _run_import(limit: int, dry_run: bool, skus=None, repair_only=False):
    dropper_state.reset("import_dry_run" if dry_run else "import")
    try:
        from dropper_pipeline import run_pipeline
        res = await run_pipeline(limit, dry_run=dry_run, skus=skus, repair_only=repair_only)
        dropper_state.last_preview = res.get("items") or []
        if dropper_state.failed:
            dropper_state.message = f"{dropper_state.failed} item(ns) requerem revisão; confira os resultados."
            if all(item.get("action") == "error" for item in res.get("items", [])):
                dropper_state.state = "error"
        await add_log("warning" if dropper_state.failed else "success", f"Dropper {'simulação' if dry_run else 'importação'}: {len(res.get('items') or [])} itens; {dropper_state.failed} falhas/pendências")
    except Exception as e:
        dropper_state.state = "error"
        dropper_state.message = str(e)[:220]
        await add_log("error", f"Dropper import falhou: {str(e)[:180]}")
    finally:
        dropper_state.finish()


@router.get("/status")
async def status() -> dict:
    total = await db[COLLECTION].count_documents({})
    last = await db[COLLECTION].find_one({}, {"_id": 0}, sort=[("updated_at", -1)])
    state = dropper_state.to_dict()
    if not state["last_preview"] and state["state"] == "idle" and not dropper_state.started_at:
        saved = await db.dropper_runs.find_one({}, {"_id": 0}, sort=[("updated_at", -1)])
        state["last_preview"] = (saved or {}).get("items", [])
        state["historical_result"] = bool(saved)
        state["result_updated_at"] = (saved or {}).get("updated_at")
        state["run_id"] = (saved or {}).get("id")
    return {
        **state,
        "credentials": _creds_status(),
        "chromium": chromium_status(),
        "cached_products": total,
        "last_product_at": (last or {}).get("updated_at"),
    }


@router.post("/login-test")
async def login_test() -> dict:
    if dropper_state.state == "running":
        raise HTTPException(409, "Robô Dropper já está em execução")
    await _ensure_chromium_installed()
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=_find_chromium_binary(), args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = await (await browser.new_context()).new_page()
        try:
            ok = await _login(page)
            return {"ok": ok, "url_after_login": page.url if ok else None}
        finally:
            await browser.close()


@router.post("/scrape/start")
async def scrape_start(req: DropperRunRequest) -> dict:
    if dropper_state.state == "running":
        raise HTTPException(409, "Robô Dropper já está em execução")
    dropper_state.reset("scrape")
    dropper_state.task = asyncio.create_task(_run_scrape(req.max_products))
    return {"ok": True, "started": True, "action": "scrape", "max_products": req.max_products}


@router.get("/products")
async def products(limit: int = 20) -> list[dict]:
    docs = await db[COLLECTION].find({}, {"_id": 0}).sort("updated_at", -1).limit(max(1, min(limit, 100))).to_list(max(1, min(limit, 100)))
    for doc in docs:
        doc["facts"] = extract_facts(doc.get("raw_description") or "")
        plan = build_variation_plan(detector_text(doc), doc.get("raw_title") or "")
        doc["variation_plan"] = plan
        doc["variations"] = [e["value"] for e in plan["entries"]] if plan["status"] == "ready" else []
        doc["variation_quantities"] = {e["value"]: e["stock"] for e in plan["entries"] if e["stock"] is not None}
    return docs


@router.post("/supplier/ensure")
async def supplier_ensure() -> dict:
    try:
        return await ensure_dropper_supplier()
    except Exception as e:
        raise HTTPException(502, str(e)[:220])


@router.post("/import/start")
async def import_start(req: DropperRunRequest) -> dict:
    if dropper_state.state == "running":
        raise HTTPException(409, "Robô Dropper já está em execução")
    skus = list(dict.fromkeys(s.strip().upper() for s in req.skus if s.strip()))
    if any(not re.fullmatch(r"PRODDP\d+", s) for s in skus):
        raise HTTPException(422, "Use somente SKUs Dropper, por exemplo PRODDP2404.")
    dropper_state.reset("import_dry_run" if req.dry_run else "import")
    dropper_state.task = asyncio.create_task(_run_import(req.max_products, req.dry_run, skus, req.repair_only))
    return {"ok": True, "started": True, "action": "import", "dry_run": req.dry_run, "max_products": req.max_products}


@router.post("/stop")
async def stop() -> dict:
    dropper_state.stop_flag = True
    await add_log("warning", "Dropper: parada solicitada")
    return {"ok": True}


@router.get("/discovery")
async def discovery() -> dict:
    """Safe layout discovery: returns URLs/texts only, never credentials."""
    await _ensure_chromium_installed()
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=_find_chromium_binary(), args=["--no-sandbox", "--disable-dev-shm-usage"])
        context = await browser.new_context(viewport={"width": 1366, "height": 900})
        page = await context.new_page()
        try:
            ok = await _login(page)
            if not ok:
                return {"ok": False, "reason": "login_failed"}
            anchors = await page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href], button'))
                .map((e) => ({text:(e.innerText||e.textContent||'').trim().slice(0,120), href:e.href || ''}))
                .filter(x => x.text || x.href).slice(0,120)"""
            )
            snippets = []
            for href in [a.get("href") for a in anchors if a.get("href")][:12]:
                try:
                    await page.goto(href, wait_until="domcontentloaded", timeout=25000)
                    await page.wait_for_timeout(800)
                    txt = await page.evaluate("() => document.body.innerText.slice(0,700)")
                    snippets.append({"url": page.url, "text": _norm_text(txt)[:700]})
                except Exception:
                    continue
            return {"ok": True, "url": page.url, "anchors": anchors, "snippets": snippets}
        finally:
            await browser.close()