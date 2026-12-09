from __future__ import annotations

import argparse
import asyncio
import csv
import getpass
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin

from playwright.async_api import BrowserContext, Page, TimeoutError as PlaywrightTimeoutError, async_playwright

DEFAULT_CATALOG_URL = "https://app.jonhdrop.com.br/dashboard/catalog"
DEFAULT_OUTPUT = r"D:\JonhDrop Imaggens\robo-jonhdrop\Imagens Jonh"


def normalize(value: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", (value or "").upper())


def safe_name(value: str) -> str:
    value = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "_", value or "").strip(" .")
    return value[:160] or "SEM_SKU"


def filename_from_url(url: str, index: int, content_type: str = "") -> str:
    raw = url.split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[-1]
    raw = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
    if not raw:
        raw = f"imagem_{index:02d}"
    if "." not in raw:
        ext = {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(content_type.split(";", 1)[0], ".jpg")
        raw += ext
    return f"{index:02d}_{raw[:140]}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Baixa imagens do catálogo JonhDrop por SKU ou catálogo completo.")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Pasta raiz do banco de imagens.")
    parser.add_argument("--catalog-url", default=DEFAULT_CATALOG_URL)
    parser.add_argument("--sku", default="", help="Baixa somente este SKU. Se omitido, baixa todo o catálogo.")
    parser.add_argument("--max-products", type=int, default=0, help="Limite para teste. Zero significa todos.")
    parser.add_argument("--headless", action="store_true", help="Executa sem janela. A primeira execução deve ser sem esta opção.")
    parser.add_argument("--dry-run", action="store_true", help="Navega e lista os SKUs, mas não grava imagens.")
    parser.add_argument("--restart", action="store_true", help="Apaga o progresso salvo e começa o catálogo novamente.")
    return parser.parse_args()


def prompt_credentials() -> tuple[str, str]:
    print("Login do JonhDrop (os dados ficam somente nesta execução e não são gravados).")
    email = input("E-mail ou usuário: ").strip()
    password = getpass.getpass("Senha do JonhDrop: ")
    if not email or not password:
        raise SystemExit("E-mail e senha são obrigatórios.")
    return email, password


async def login(page: Page, email: str, password: str) -> tuple[bool, str]:
    await page.goto("https://app.jonhdrop.com.br/login", wait_until="domcontentloaded", timeout=60000)
    await page.locator('input[type="email"], input[name="email"], input[name="username"]').first.fill(email)
    await page.locator('input[type="password"], input[name="password"]').first.fill(password)
    await page.locator('button[type="submit"], button:has-text("Entrar"), button:has-text("Login")').first.click()
    await page.wait_for_timeout(2500)
    if "/login" in page.url.lower():
        text = re.sub(r"\s+", " ", await page.locator("body").inner_text())[:300].strip()
        return False, text or "O JonhDrop permaneceu na tela de login."
    return True, "Login aceito"


async def open_catalog(page: Page, catalog_url: str) -> None:
    # O endereço antigo digitado como /dashboard/catalo é corrigido para /dashboard/catalog.
    await page.goto(catalog_url, wait_until="domcontentloaded", timeout=60000)
    # Em versões que iniciam no dashboard, abre o fluxo visual solicitado pelo usuário.
    for text in ("Publicar Catálogo", "Publicar Catalogo", "Publicar catálogo", "Publicar catalogo"):
        control = page.get_by_text(text, exact=False).first
        try:
            if await control.is_visible(timeout=1000):
                await control.click()
                await page.wait_for_timeout(1200)
                break
        except Exception:
            continue
    await page.wait_for_load_state("domcontentloaded", timeout=30000)


async def extract_product_links(page: Page) -> list[str]:
    links = await page.evaluate(
        """
        () => Array.from(document.querySelectorAll('a[href], [data-href], [data-url]'))
          .map(el => el.href || el.dataset.href || el.dataset.url || '')
          .filter(href => href && !href.startsWith('javascript:'))
        """
    )
    result = []
    seen = set()
    for link in links:
        # Nunca tratar o link do menu/catalogo como produto. O JonhDrop usa
        # createv2 em algumas telas e /product ou /produto em outras.
        if any(token in link.lower() for token in ("/createv2/", "/product/", "/produto/")):
            if link not in seen:
                seen.add(link)
                result.append(urljoin(page.url, link))
    return result


async def collect_catalog_links(page: Page, on_page=None, max_pages: int = 500) -> list[str]:
    """Lê todas as páginas do catálogo, sem clicar em cadastro ou publicação."""
    result: list[str] = []
    seen = set()
    for _ in range(max_pages):
        current = await extract_product_links(page)
        for link in current:
            if link not in seen:
                seen.add(link)
                result.append(link)
        if on_page:
            on_page(result)

        # O JonhDrop alterna entre texto, setas, aria-label e paginação numérica.
        # Procuramos o controle dentro de um contêiner de paginação para não
        # clicar em setas dos carrosséis de imagens.
        next_index = await page.evaluate(
            """
            () => {
              const els = [...document.querySelectorAll('button, a, [role="button"]')];
              const norm = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
              const visible = el => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
              };
              const disabled = el => el.disabled || el.getAttribute('aria-disabled') === 'true' ||
                /disabled/.test(el.className || '');
              const inPager = el => {
                let p = el;
                for (let i = 0; i < 5 && p; i++, p = p.parentElement) {
                  const mark = norm((p.className || '') + ' ' + (p.id || ''));
                  if (/pagination|paginacao|pager|pages|page-list/.test(mark)) return true;
                }
                return false;
              };
              const mark = el => norm([
                el.innerText, el.getAttribute('aria-label'), el.getAttribute('title'),
                el.getAttribute('data-testid'), el.className
              ].join(' '));
              const candidates = els.filter(el => visible(el) && !disabled(el) && inPager(el));
              const next = candidates.find(el => /next|proxim|seguinte|avancar|avancar|›|»/.test(mark(el)));
              if (next) return els.indexOf(next);
              const active = candidates.find(el => el.getAttribute('aria-current') === 'page' || /active|selected/.test(mark(el)));
              const currentNumber = active ? parseInt((active.innerText || '').trim(), 10) : NaN;
              if (!Number.isNaN(currentNumber)) {
                const numbered = candidates.find(el => parseInt((el.innerText || '').trim(), 10) === currentNumber + 1);
                if (numbered) return els.indexOf(numbered);
              }
              return -1;
            }
            """
        )
        if next_index is None or next_index < 0:
            break
        try:
            before_signature = tuple(await extract_product_links(page))
            await page.locator('button, a, [role="button"]').nth(next_index).click()
            for _wait in range(12):
                await page.wait_for_timeout(500)
                after_signature = tuple(await extract_product_links(page))
                if after_signature != before_signature:
                    break
            if tuple(await extract_product_links(page)) == before_signature:
                break
        except Exception:
            break
    return result


async def extract_sku(page: Page) -> str:
    selectors = [
        'input[name="sku"]', 'input[name="codigo"]', 'input#sku', 'input[placeholder*="SKU"]',
        '[data-testid*="sku"]', '[class*="sku"]',
    ]
    for selector in selectors:
        try:
            loc = page.locator(selector).first
            if await loc.is_visible(timeout=500):
                value = (await loc.input_value()).strip() if await loc.evaluate("el => el.tagName === 'INPUT'") else (await loc.inner_text()).strip()
                if value:
                    return value
        except Exception:
            pass
    text = await page.locator("body").inner_text()
    match = re.search(r"\bSKU\s*[:#-]?\s*([A-Za-z0-9][A-Za-z0-9._/-]{2,})", text, re.I)
    return match.group(1).strip() if match else ""


async def extract_images(page: Page) -> list[str]:
    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    await page.wait_for_timeout(700)
    urls = await page.evaluate(
        """
        () => {
          const out = new Set();
          const valid = u => u && !u.startsWith('data:') && !u.startsWith('blob:');
          const heading = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,div,span,label')]
            .find(el => (el.innerText || el.textContent || '').trim().toUpperCase() === 'IMAGES');
          let root = document.body;
          let selected = [];
          if (heading) {
            // Sobe somente até encontrar o menor contêiner que contém as
            // imagens posteriores ao título IMAGES. Isso exclui o custo e os
            // elementos que aparecem antes da seção.
            let node = heading.parentElement;
            for (let i = 0; i < 7 && node; i++, node = node.parentElement) {
              const imgs = [...node.querySelectorAll('img')].filter(img =>
                Boolean(heading.compareDocumentPosition(img) & Node.DOCUMENT_POSITION_FOLLOWING)
              );
              if (imgs.length) { root = node; selected = imgs; break; }
            }
          }
          const all = selected.length ? selected : [...root.querySelectorAll('img')];
          for (const img of all) {
            for (const u of [img.currentSrc, img.src, img.dataset.src, img.dataset.original, img.dataset.lazy]) {
              if (valid(u)) { out.add(u); break; }
            }
          }
          for (const el of root.querySelectorAll('[style*="background"], [class*="gallery"], [class*="carousel"], [class*="photo"]')) {
            if (heading && !(heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
            const bg = getComputedStyle(el).backgroundImage || '';
            const match = bg.match(/url\\(["']?(.+?)["']?\\)/);
            if (match && valid(match[1])) out.add(match[1]);
          }
          return [...out];
        }
        """
    )
    return list(dict.fromkeys(str(url) for url in urls if url))


async def download_images(context: BrowserContext, urls: Iterable[str], folder: Path, dry_run: bool) -> list[dict]:
    folder.mkdir(parents=True, exist_ok=True)
    manifest = []
    # O hash dos arquivos já existentes evita duplicação mesmo quando o
    # usuário reinicia o catálogo ou apaga o arquivo de progresso.
    seen_hashes = set()
    for existing in folder.iterdir():
        if existing.is_file():
            try:
                seen_hashes.add(hashlib.sha256(existing.read_bytes()).hexdigest())
            except OSError:
                pass
    for index, url in enumerate(urls, start=1):
        if dry_run:
            manifest.append({"url": url, "status": "dry_run"})
            continue
        try:
            response = await context.request.get(url, timeout=30000)
            if not response.ok:
                manifest.append({"url": url, "status": f"http_{response.status}"})
                continue
            body = await response.body()
            if not body:
                manifest.append({"url": url, "status": "arquivo_vazio"})
                continue
            digest = hashlib.sha256(body).hexdigest()
            if digest in seen_hashes:
                manifest.append({"url": url, "status": "ja_existia", "sha256": digest})
                continue
            seen_hashes.add(digest)
            content_type = response.headers.get("content-type", "image/jpeg")
            path = folder / filename_from_url(url, index, content_type)
            if path.exists():
                path = folder / f"{index:02d}_{digest[:10]}{path.suffix}"
            path.write_bytes(body)
            manifest.append({"url": url, "status": "baixada", "arquivo": path.name, "sha256": digest})
        except Exception as exc:
            manifest.append({"url": url, "status": "erro", "erro": str(exc)[:200]})
    return manifest


async def run(args: argparse.Namespace) -> int:
    requested_sku = (args.sku or "").strip()
    if not requested_sku:
        requested_sku = input("SKU específico (pressione Enter para baixar todo o catálogo): ").strip()
    requested_key = normalize(requested_sku)

    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    state_path = output / "progresso_johndrop.json"
    report_path = output / "relatorio_johndrop.json"
    state = {}
    if state_path.exists() and not args.restart:
        try:
            candidate = json.loads(state_path.read_text(encoding="utf-8"))
            if candidate.get("catalog_url") == args.catalog_url and candidate.get("requested_key", "") == requested_key:
                state = candidate
                choice = input("Foi encontrado progresso salvo. Continuar de onde parou? [S/n]: ").strip().lower()
                if choice in {"n", "nao", "não", "r", "reiniciar"}:
                    state = {}
        except Exception:
            state = {}
    if args.restart:
        state = {}
    report = {
        "started_at": state.get("started_at") or datetime.now(timezone.utc).isoformat(),
        "items": state.get("report_items") or [],
    }
    completed_links = set(state.get("completed_links") or [])

    def save_progress(links: list[str] | None = None) -> None:
        payload = {
            "catalog_url": args.catalog_url,
            "requested_key": requested_key,
            "links": links if links is not None else state.get("links", []),
            "completed_links": sorted(completed_links),
            "report_items": report["items"],
            "started_at": report["started_at"],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        state.update(payload)
        state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=args.headless)
        context = await browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
        page = await context.new_page()
        try:
            logged_in = False
            for attempt in range(1, 4):
                email, password = prompt_credentials()
                ok, detail = await login(page, email, password)
                if ok:
                    logged_in = True
                    break
                print(f"Login não aceito na tentativa {attempt}/3.")
                print(f"Mensagem do JonhDrop: {detail}")
            if not logged_in:
                raise RuntimeError("O JonhDrop não aceitou o login após três tentativas.")
            await open_catalog(page, args.catalog_url)
            print("Verificando todas as páginas do catálogo. Os itens concluídos serão pulados.")
            # Revarre desde a primeira página em cada execução. Isso atualiza a
            # lista quando o catálogo cresceu e corrige estados antigos que
            # continham somente a primeira página.
            links = await collect_catalog_links(page, on_page=save_progress)
            if not links:
                links = list(state.get("links") or [])
            if not links:
                raise RuntimeError("Nenhum produto foi encontrado no catálogo. O layout ou o filtro pode ter mudado.")
            print(f"Itens do catálogo encontrados: {len(links)}")
            if args.max_products:
                links = links[: args.max_products]
            save_progress(links)

            for number, link in enumerate(links, start=1):
                if link in completed_links:
                    continue
                detail = await context.new_page()
                try:
                    await detail.goto(link, wait_until="domcontentloaded", timeout=60000)
                    sku = await extract_sku(detail)
                    key = normalize(sku)
                    if not sku:
                        report["items"].append({"url": link, "status": "sem_sku"})
                        completed_links.add(link)
                        save_progress(links)
                        continue
                    if requested_key and key != requested_key:
                        report["items"].append({"sku": sku, "url": link, "status": "fora_do_sku_solicitado"})
                        completed_links.add(link)
                        save_progress(links)
                        continue
                    images = await extract_images(detail)
                    folder = output / safe_name(sku)
                    files = await download_images(context, images, folder, args.dry_run)
                    item = {"sku": sku, "url": link, "status": "ok", "images_found": len(images), "files": files}
                    report["items"].append(item)
                    completed_links.add(link)
                    save_progress(links)
                    print(f"[{number}/{len(links)}] {sku}: {len(images)} imagem(ns)")
                except PlaywrightTimeoutError:
                    report["items"].append({"url": link, "status": "timeout"})
                    save_progress(links)
                except Exception as exc:
                    report["items"].append({"url": link, "status": "erro", "erro": str(exc)[:300]})
                    save_progress(links)
                finally:
                    await detail.close()
        finally:
            await browser.close()

    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    save_progress(links)
    with report_path.with_suffix(".csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=["sku", "url", "status", "images_found"])
        writer.writeheader()
        for item in report["items"]:
            writer.writerow({k: item.get(k, "") for k in writer.fieldnames})
    print(f"Relatório salvo em: {report_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(run(parse_args())))
    except KeyboardInterrupt:
        print("Interrompido pelo usuário.")
        raise SystemExit(130)
