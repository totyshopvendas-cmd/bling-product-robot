"""JohnDrop Playwright automation bot.

Runs in background, navigates JohnDrop catalog, processes pending products,
applies title cleaning + price lookup, and submits the creation form.

Designed to fail gracefully if Playwright/Chromium is not installed.
"""
import asyncio
import os
import re
import sys

# Cache local do Chromium: usa PLAYWRIGHT_BROWSERS_PATH (definido no .env/.bat)
# ou, por padrão, a pasta tools/ms-playwright dentro do projeto.
if os.path.isdir("/pw-browsers") and not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "/pw-browsers"
if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "ms-playwright"
    )

from datetime import datetime, timezone
from typing import Optional, Tuple

from title_cleaner import clean_title
from pricing_service import lookup_price
from robot_service import robot, add_log
from db import db


JOHNDROP_LOGIN_URL = "https://app.jonhdrop.com.br/login"
JOHNDROP_CATALOG_BASE_URL = "https://app.jonhdrop.com.br/dashboard/catalog"
JOHNDROP_CATALOG_URL = f"{JOHNDROP_CATALOG_BASE_URL}?integration_filter=without_integration"
INTEGRATION_NAME = "TotyShop-Bling"
SKU_ALLOWED_RE = re.compile(r"[^A-Za-z0-9\-]")
DELAY_BETWEEN_PRODUCTS_S = 25  # pause após cadastrar com sucesso (evita rate-limit do JohnDrop)


async def _interruptible_sleep(seconds: float) -> None:
    """Dorme em passos curtos para que o botão Parar funcione rápido."""
    remaining = max(0.0, float(seconds or 0))
    while remaining > 0 and not robot.stop_flag:
        step = min(0.25, remaining)
        await asyncio.sleep(step)
        remaining -= step


def _stopped() -> bool:
    return bool(robot.stop_flag)


async def _save_credentials(username: str, password: str):
    await db.settings.update_one(
        {"key": "johndrop_creds"},
        {"$set": {"key": "johndrop_creds", "value": {"username": username, "password": password}}},
        upsert=True,
    )


async def _get_credentials():
    doc = await db.settings.find_one({"key": "johndrop_creds"}, {"_id": 0})
    if not doc:
        return None
    return doc.get("value")


_EXPECTED_VERSION_CACHE: dict = {"version": None, "checked": False}


def _expected_chromium_version() -> Optional[str]:
    """Não executa mais o CLI do Playwright (que travava no Windows).

    O navegador é localizado por _find_chromium_binary(): primeiro Edge/Chrome
    instalados no Windows, depois os diretórios do Playwright via glob.
    """
    _EXPECTED_VERSION_CACHE["checked"] = True
    _EXPECTED_VERSION_CACHE["version"] = None
    return None


def _browser_platform_dirs() -> tuple:
    """Subpastas possíveis do Chromium conforme o sistema operacional."""
    if os.name == "nt":
        return (
            ("chrome-win", "headless_shell.exe"),
            ("chrome-win64", "headless_shell.exe"),
            ("chrome-win", "chrome.exe"),
            ("chrome-win64", "chrome.exe"),
        )
    if sys.platform == "darwin":
        return (
            ("chrome-mac", "headless_shell"),
            ("chrome-mac", "Chromium"),
            ("chrome-mac-arm64", "Chromium"),
        )
    return (
        ("chrome-linux", "headless_shell"),
        ("chrome-linux64", "headless_shell"),
        ("chrome-linux", "chrome"),
        ("chrome-linux64", "chrome"),
    )


def _expected_chromium_path() -> Optional[str]:
    """Return the exact headless_shell path the current Playwright version expects."""
    version = _expected_chromium_version()
    if not version:
        return None
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "ms-playwright"
    )
    for subdir, exe in _browser_platform_dirs():
        candidate = os.path.join(base, f"chromium_headless_shell-{version}", subdir, exe)
        if os.path.isfile(candidate):
            return candidate
    subdir, exe = _browser_platform_dirs()[0]
    return os.path.join(base, f"chromium_headless_shell-{version}", subdir, exe)


def _system_browser_binary() -> Optional[str]:
    """No Windows, usa Edge ou Chrome já instalados (evita baixar o Chromium)."""
    if os.name != "nt":
        return None
    bases = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    rels = [
        r"Microsoft\Edge\Application\msedge.exe",
        r"Google\Chrome\Application\chrome.exe",
    ]
    for base in bases:
        if not base:
            continue
        for rel in rels:
            candidate = os.path.join(base, rel)
            if os.path.isfile(candidate):
                return candidate
    return None


def _find_chromium_binary() -> Optional[str]:
    """Locate a usable chromium binary for Linux, Windows or macOS."""
    system = _system_browser_binary()
    if system:
        return system
    expected = _expected_chromium_path()
    if expected and os.path.isfile(expected):
        return expected
    import glob
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "ms-playwright"
    )
    patterns = []
    for subdir, exe in _browser_platform_dirs():
        patterns.append(os.path.join(base, "chromium_headless_shell-*", subdir, exe))
        patterns.append(os.path.join(base, "chromium-*", subdir, exe))
    for pat in patterns:
        for m in glob.glob(pat):
            if os.path.isfile(m):
                return m
    return None


async def _ensure_chromium_installed() -> bool:
    """Wait for one completed on-demand installation, shared by all callers."""
    from chromium_runtime import ensure_installed
    return await ensure_installed(_find_chromium_binary, _expected_chromium_path, add_log)


def chromium_status() -> dict:
    """Public helper used by /api/system/chromium-status endpoint."""
    from chromium_runtime import binary_ready, installation_in_progress
    expected = _expected_chromium_path()
    found = _find_chromium_binary()
    installing = installation_in_progress()
    return {
        "installed": binary_ready(found or expected) and not installing,
        "installing": installing,
        "path": found,
        "expected": expected,
        "matches_expected": bool(expected) and bool(found) and (found == expected),
        "browsers_path": os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "ms-playwright"
        ),
    }


async def _playwright_available() -> bool:
    """Verify both the python package AND the chromium binary are usable."""
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return False
    # Ensure chromium is installed (will install if missing — blocks until ready)
    if not await _ensure_chromium_installed():
        return False
    # Não faz mais um teste de abrir/fechar navegador (no Windows podia levar
    # minutos). Apenas confirma que existe Edge/Chrome/Chromium localizável.
    from chromium_runtime import binary_ready
    binary = _find_chromium_binary()
    if not binary or not binary_ready(binary):
        await add_log("error", "Navegador (Edge/Chrome) não encontrado no PC.")
        return False
    return True


async def _safe_enrich_bling(sku: str, cleaned_title: str, raw_description: str,
                              johndrop_id: Optional[str] = None, cost: Optional[float] = None,
                              images: Optional[list] = None) -> None:
    """Run Bling enrichment in background — never raises, just logs.
    If the LLM budget is exhausted, flips a flag so the main loop stops queueing more work."""
    try:
        import bling_enrichment
        await bling_enrichment.enrich_product_by_sku(
            sku, cleaned_title, raw_description,
            johndrop_id=johndrop_id, cost=cost, images=images,
            allow_variations=True,
        )
    except Exception as e:
        msg = str(e)
        await add_log("error", f"Bling enrichment background falhou para {sku}: {msg}")
        if "Budget has been exceeded" in msg or "budget" in msg.lower():
            robot.message = (
                "Saldo da Universal Key esgotado. Recarregue em "
                "Profile → Universal Key → Add Balance e use 'Enriquecer em Lote' para reprocessar."
            )
            robot.llm_budget_exhausted = True


async def run_bot(max_products: int = 10, dry_run: bool = True):
    """Main bot loop. Set robot.state during execution."""
    if robot.state != "running":
        robot.state = "running"
    if robot.started_at is None:
        robot.started_at = datetime.now(timezone.utc)
    try:
        await add_log("info", f"Robô iniciado (max={max_products}, dry_run={dry_run})")
        creds = await _get_credentials()
        if not creds:
            robot.state = "error"
            robot.message = "Credenciais JohnDrop não configuradas"
            await add_log("error", "Credenciais JohnDrop ausentes. Configure em Configurações.")
            return
        if _stopped():
            await add_log("warning", "Robô interrompido antes de iniciar")
            return

        await add_log("info", "Verificando navegador (Edge/Chrome) e login...")
        if not await _playwright_available():
            robot.state = "error"
            robot.message = "Navegador não disponível no PC"
            await add_log(
                "error",
                "Navegador indisponível. Modo MOCKED ativo — gerando títulos sem cadastrar."
            )
            await _run_mock(max_products)
            return

        await _run_playwright(creds["username"], creds["password"], max_products, dry_run)
    except asyncio.CancelledError:
        robot.message = robot.message or "Robô interrompido pelo usuário"
        await add_log("warning", "Execução do robô cancelada")
        raise
    except Exception as e:
        await add_log("error", f"Falha na execução do robô: {str(e)[:200]}")
        robot.state = "error"
        robot.message = str(e)[:200]
    finally:
        robot.current_product = None
        robot.finished_at = datetime.now(timezone.utc)
        if robot.state == "running":
            robot.state = "idle"


async def _run_mock(max_products: int):
    """MOCKED execution path when Playwright is unavailable.
    Picks sample raw titles from a static list to demonstrate cleaning + pricing."""
    samples = [
        ("Caneta Touch Screen Stylus Universal Para Tablet e Celular XLS B125 / A-P18", 21.99),
        ("(KA-1369 (4X AAA)) Carregador de Pilhas com LED + 04 Pilhas AAA Recarregáveis Kapbom KA-1369", 29.49),
        ("(KA-S079) Câmera Segurança Babá Eletrônica Wi-fi 360° Kapbom KA-S079", 64.99),
        ("(KA-1100) Adaptador USB Receptor Wireless para Rede WiFi Sem Fio PC Notebook Kapbom KA-1100", 7.49),
        ("(EL-1931) Caneta Peeling Ultrassônico E Ionização Portátil Anti Cravos E Acne Eletromex EL-1931", 21.99),
    ]
    for i, (raw, cost) in enumerate(samples[:max_products]):
        if robot.stop_flag:
            await add_log("warning", "Robô interrompido pelo usuário")
            break
        robot.current_product = raw[:60]
        robot.processed += 1
        result = clean_title(raw)
        price = await lookup_price(cost)
        if not price.found:
            robot.failed += 1
            await add_log("error", f"Preço não encontrado para custo {cost}", raw_title=raw)
            continue
        await add_log(
            "success",
            f"[MOCKED] Pronto para cadastrar: {result['cleaned']} | Preço: {price.sale_price_int}",
            raw_title=raw,
            cleaned_title=result["cleaned"],
            sale_price=price.sale_price_int,
        )
        robot.success += 1
        await _interruptible_sleep(0.5)


CARD_SELECTOR = (
    'a[href*="/dashboard/product/createv2/"], '
    'a:has-text("Cadastrar Produto"), '
    'button:has-text("Cadastrar Produto")'
)


async def _login_johndrop(page, username: str, password: str) -> bool:
    """Login on JohnDrop. Returns True on success (tolerante a login SPA/lento)."""
    await add_log("info", "Abrindo página de login JohnDrop...")
    try:
        await asyncio.wait_for(
            page.goto(JOHNDROP_LOGIN_URL, wait_until="domcontentloaded", timeout=45000),
            timeout=55,
        )
    except asyncio.TimeoutError:
        await add_log("error", "Tempo esgotado ao abrir a página de login do JohnDrop (55s). Verifique sua internet.")
        return False
    except Exception as e:
        await add_log("error", f"Erro ao abrir página de login JohnDrop: {str(e)[:160]}")
        return False
    await add_log("info", "Página de login carregada; preenchendo credenciais...")
    try:
        await page.wait_for_selector('input[type="email"], input[name="email"]', timeout=15000)
    except Exception:
        await page.wait_for_timeout(1500)
    email_sel = 'input[type="email"], input[name="email"]'
    pass_sel = 'input[type="password"], input[name="password"]'
    try:
        await page.fill(email_sel, username)
        await page.fill(pass_sel, password)
    except Exception as e:
        await add_log("error", f"Campo de login JohnDrop não encontrado: {str(e)[:140]}")
        return False
    try:
        submit = page.locator('button[type="submit"]').first
        if await submit.count() == 0:
            submit = page.locator('button:has-text("Entrar"), button:has-text("Login")').first
        await submit.click(timeout=15000)
    except Exception as e:
        await add_log("error", f"Não foi possível clicar em Entrar no JohnDrop: {str(e)[:140]}")
        return False
    import time as _time
    deadline = _time.monotonic() + 45
    while _time.monotonic() < deadline and "login" in (page.url or "").lower():
        await asyncio.sleep(0.5)
    if "login" in (page.url or "").lower():
        # Pode ser login por SPA que demora a trocar a URL; espera um pouco mais.
        await page.wait_for_timeout(1500)
    if "login" in (page.url or "").lower():
        try:
            snippet = await page.evaluate("() => (document.querySelector('.alert, .error, [role=alert]')?.innerText || '').slice(0, 200)")
        except Exception:
            snippet = ""
        await add_log("error", f"Falha no login JohnDrop — verifique credenciais. {snippet}".strip())
        return False
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    await add_log("success", "Login JohnDrop OK")
    return True


async def _open_catalog(page) -> None:
    """Open catalog page, apply filter 'Todos que eu não cadastrei' via dropdown + search button.
    Resilient against ERR_ABORTED (page redirects still in flight)."""
    last_err = None
    for attempt in range(3):
        try:
            await page.goto(JOHNDROP_CATALOG_BASE_URL, wait_until="domcontentloaded", timeout=60000)
            last_err = None
            break
        except Exception as e:
            last_err = e
            msg = str(e)
            if "ERR_ABORTED" in msg or "ERR_TIMED_OUT" in msg:
                await add_log("info", f"Catálogo: nav aborted, retry {attempt + 1}/3")
                await page.wait_for_timeout(2500)
                continue
            raise
    if last_err:
        raise last_err

    await add_log("info", "Acessando Publicar Catálogo...")

    # Try explicit dropdown flow: select "Todos que eu não cadastrei" + click search
    applied_via_ui = False
    try:
        # The integration filter <select> usually has options like
        # "Todos", "Todos que eu cadastrei", "Todos que eu não cadastrei"
        selects = await page.query_selector_all("select")
        for sel in selects:
            options_text = await sel.evaluate(
                "el => Array.from(el.options).map(o => o.textContent).join('||')"
            )
            if options_text and "não cadastrei" in options_text.lower():
                # Select option matching "não cadastrei" (case-insensitive)
                opt_value = await sel.evaluate(
                    "el => { const o = Array.from(el.options).find(x => x.textContent.toLowerCase().includes('não cadastrei')); return o ? o.value : null; }"
                )
                if opt_value is not None:
                    await sel.select_option(value=opt_value)
                    await add_log("info", "Filtro 'Todos que eu não cadastrei' selecionado")
                    applied_via_ui = True
                break
        if applied_via_ui:
            # Click the blue magnifying glass search button (submit form)
            search_btn = await page.query_selector(
                'button[type="submit"], button:has(i.fa-search), button:has(svg.lucide-search)'
            )
            if search_btn:
                await search_btn.click()
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
                await page.wait_for_timeout(1500)
                await add_log("info", "Botão de busca (lupa) clicado")
    except Exception as e:
        await add_log("warning", f"Falha ao aplicar filtro via UI ({str(e)[:120]}). Usando URL.")

    if not applied_via_ui:
        await page.goto(JOHNDROP_CATALOG_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(1500)

    # Wait for product cards to render
    try:
        await page.wait_for_selector(CARD_SELECTOR, timeout=15000)
    except Exception:
        await add_log("warning", "Selector de produtos não apareceu em 15s — sem produtos pendentes ou layout mudou")
        try:
            snippet = await page.evaluate(
                "() => document.querySelector('.content-page, main, body')?.innerText?.slice(0, 600) || ''"
            )
            if snippet:
                await add_log("info", f"Página: {snippet[:400]}")
        except Exception:
            pass


async def _select_integration(page) -> bool:
    """Click the TotyShop-Bling integration card on the product create page."""
    try:
        # Strategy 1: click by visible text 'TotyShop-Bling'
        loc = page.locator(f'text="{INTEGRATION_NAME}"').first
        if await loc.count() > 0:
            # Click the parent card (avoid clicking just the label text)
            await loc.click()
            await page.wait_for_timeout(500)
            return True
    except Exception:
        pass

    try:
        # Strategy 2: click any element whose innerText contains the integration name
        clicked = await page.evaluate(
            f"""
            () => {{
                const els = Array.from(document.querySelectorAll('div, label, button, span'));
                const target = els.find(e =>
                    (e.innerText || '').trim() === '{INTEGRATION_NAME}'
                );
                if (target) {{
                    (target.closest('label') || target).click();
                    return true;
                }}
                return false;
            }}
            """
        )
        if clicked:
            await page.wait_for_timeout(500)
            return True
    except Exception:
        pass

    await add_log("warning", f"Não encontrei o botão da integração '{INTEGRATION_NAME}'")
    return False


async def _clean_sku_field(page) -> Optional[str]:
    """Read SKU field, strip non-alphanumeric (except hyphen) AND descriptive suffixes.
    Returns cleaned sku."""
    sku_input = await page.query_selector('input[name="sku"], input#sku, input[placeholder*="Sku"], input[placeholder*="SKU"]')
    if not sku_input:
        return None
    current = (await sku_input.input_value() or "").strip()
    # 1. Remove descriptive suffixes BEFORE stripping special chars
    SUFFIX_RE = re.compile(
        r"(com\s*tampa|sem\s*tampa|com\s*tampa\.?|c/?tampa|s/?tampa|"
        r"com\s*alça|sem\s*alça|com\s*nf|sem\s*nf|"
        r"\bml\b|\bun\b|\bunid\b|\bpc?s?\b|\bkit\b)",
        re.IGNORECASE,
    )
    cleaned_text = SUFFIX_RE.sub("", current).strip()
    # 2. Keep only letters, digits, hyphen
    cleaned = SKU_ALLOWED_RE.sub("", cleaned_text)
    # 3. Trim trailing hyphens
    cleaned = cleaned.strip("-")
    if cleaned and cleaned != current:
        await sku_input.fill(cleaned)
        await add_log("info", f"SKU limpo: '{current}' → '{cleaned}'")
    return cleaned or None


async def _fill_sale_price(page, sale_price: int) -> bool:
    """Fill the 'Preço de Venda' field by locating the input next to that label
    and typing the digits via keyboard so currency masks/React handlers fire."""
    value_str = str(sale_price)

    # Find ALL candidate inputs first, then prefer visible ones.
    handle = await page.evaluate_handle(
        """
        () => {
            const norm = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();
            const target = 'preco de venda';
            const isVisible = (el) => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) return false;
                const st = window.getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                return true;
            };

            const candidates = [];

            // 1. Inputs by placeholder
            for (const inp of document.querySelectorAll('input')) {
                if (norm(inp.placeholder).includes(target)) candidates.push(inp);
            }

            // 2. Labels/spans/divs whose text equals "Preço de Venda" → find nearby input
            const labels = Array.from(document.querySelectorAll('label, span, div, td, th, p'))
                .filter(el => {
                    const t = norm(el.innerText || el.textContent || '');
                    return t === target || (t.includes(target) && t.length < 60);
                });
            const findInputNear = (el) => {
                const found = [];
                let sib = el.nextElementSibling;
                for (let i = 0; i < 4 && sib; i++) {
                    for (const inp of sib.querySelectorAll('input[type="text"], input[type="number"], input:not([type])')) {
                        const ph = norm(inp.placeholder), nm = norm(inp.name);
                        if (!ph.includes('custo') && !nm.includes('cost')) found.push(inp);
                    }
                    if (sib.tagName === 'INPUT') {
                        const ph = norm(sib.placeholder);
                        if (!ph.includes('custo')) found.push(sib);
                    }
                    sib = sib.nextElementSibling;
                }
                let parent = el.parentElement;
                for (let i = 0; i < 5 && parent; i++) {
                    for (const inp of parent.querySelectorAll('input[type="text"], input[type="number"], input:not([type])')) {
                        const ph = norm(inp.placeholder), nm = norm(inp.name);
                        if (!ph.includes('custo') && !nm.includes('cost')) found.push(inp);
                    }
                    parent = parent.parentElement;
                }
                return found;
            };
            for (const lbl of labels) candidates.push(...findInputNear(lbl));

            // De-dup + prefer VISIBLE candidates first
            const seen = new Set();
            const unique = candidates.filter(c => !seen.has(c) && seen.add(c));
            const visible = unique.find(isVisible);
            return visible || unique[0] || null;
        }
        """
    )
    elem = handle.as_element() if handle else None
    if not elem:
        await add_log("error", "Input 'Preço de Venda' não localizado no DOM")
        return False

    try:
        # Try to scroll/focus — if not visible, fall back to JS-based focus + value injection
        is_visible = False
        try:
            is_visible = await elem.is_visible()
        except Exception:
            is_visible = False

        if not is_visible:
            await add_log("warning", "Campo 'Preço de Venda' está oculto — tentando expandir/scroll via JS")
            # Try to force scroll + remove hidden styles via JS
            await page.evaluate(
                """el => {
                    el.scrollIntoView({block: 'center'});
                    // Remove hidden ancestors if any
                    let cur = el;
                    for (let i = 0; i < 6 && cur; i++) {
                        const s = window.getComputedStyle(cur);
                        if (s.display === 'none') cur.style.display = 'block';
                        if (s.visibility === 'hidden') cur.style.visibility = 'visible';
                        cur = cur.parentElement;
                    }
                    el.focus();
                }""",
                elem,
            )
            await page.wait_for_timeout(400)

        # Now try scroll_into_view with shorter timeout
        try:
            await elem.scroll_into_view_if_needed(timeout=5000)
        except Exception:
            pass  # already tried via JS

        # Try click; if it fails, dispatch keyboard events directly
        try:
            await elem.click(click_count=3, timeout=5000)
        except Exception:
            await elem.focus()

        await page.keyboard.press("Backspace")
        for ch in value_str:
            await page.keyboard.type(ch, delay=40)
        await page.keyboard.press("Tab")

        try:
            final_value = await elem.input_value()
        except Exception:
            final_value = ""
        if not final_value:
            # Last-resort: set value via JS + fire input event
            try:
                await page.evaluate(
                    """([el, v]) => {
                        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                        setter.call(el, v);
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        el.dispatchEvent(new Event('blur', {bubbles: true}));
                    }""",
                    [elem, value_str],
                )
                await page.wait_for_timeout(300)
                final_value = await elem.input_value()
            except Exception:
                pass
        if not final_value:
            await add_log("warning", f"Preço de Venda parece vazio após digitar ({value_str})")
            return False
        await add_log("info", f"Preço de Venda preenchido: '{final_value}' (esperado: {value_str})")
        return True
    except Exception as e:
        await add_log("error", f"Erro ao digitar preço: {e}")
        return False


async def _read_product_fields(page) -> Tuple[str, float]:
    """Read raw title and cost from JohnDrop product creation form."""
    raw_title = ""
    if await page.query_selector('input[name="name"], input#name, input[placeholder*="Nome"]'):
        raw_title = await page.input_value('input[name="name"], input#name, input[placeholder*="Nome"]')
    cost = 0.0
    cost_input = await page.query_selector('input[placeholder*="Custo"], input[name="cost"], input#cost')
    if cost_input:
        cost_text = (await cost_input.input_value() or "0").strip()
        cost = _parse_brl_number(cost_text)
    return raw_title, cost


async def _read_product_images(page) -> list:
    """Extract all image URLs from JohnDrop product creation form.
    Handles: <img src>, <img data-src> (lazy-load), CSS background-image, and
    product carousels. Forces a brief scroll to trigger lazy-load."""
    try:
        # Scroll to force lazy-loaded images to render
        try:
            await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight/2)")
            await page.wait_for_timeout(800)
            await page.evaluate("() => window.scrollTo(0, 0)")
            await page.wait_for_timeout(500)
        except Exception:
            pass

        urls = await page.evaluate(
            """
            () => {
                const out = new Set();
                const isProductLike = (src) => {
                    if (!src) return false;
                    if (src.startsWith('data:') || src.startsWith('blob:')) return false;
                    const low = src.toLowerCase();
                    if (low.includes('/logo') || low.includes('/icon') || low.includes('favicon')) return false;
                    if (low.includes('/avatar') || low.includes('/profile')) return false;
                    if (low.includes('placeholder') || low.includes('default')) return false;
                    if (low.endsWith('.svg')) return false;  // skip vector icons
                    return true;
                };

                // 1. <img> tags — also check data-src, data-original, data-lazy
                for (const img of document.querySelectorAll('img')) {
                    const candidates = [
                        img.currentSrc, img.src,
                        img.getAttribute('data-src'),
                        img.getAttribute('data-original'),
                        img.getAttribute('data-lazy'),
                        img.getAttribute('data-image'),
                    ];
                    for (const s of candidates) {
                        if (s && isProductLike(s)) {
                            // skip tiny images (icons)
                            if (img.naturalWidth > 0 && img.naturalWidth < 80) break;
                            out.add(s);
                            break;
                        }
                    }
                }
                // 2. CSS background-image on common containers
                const containers = document.querySelectorAll(
                    '.image, .img, .photo, .picture, .thumbnail, .gallery img, .carousel img, ' +
                    '[class*="image"], [class*="img"], [class*="photo"], [class*="gallery"]'
                );
                for (const el of containers) {
                    const bg = window.getComputedStyle(el).backgroundImage;
                    const m = bg.match(/url\\(["']?(.+?)["']?\\)/);
                    if (m && isProductLike(m[1])) out.add(m[1]);
                }
                return Array.from(out);
            }
            """
        )
        result = [u for u in (urls or []) if u]

        # LIMPEZA MÍNIMA — mantém TODAS as fotos do produto:
        # 1. Remove só o lixo puro (HTML, avatar, logo).
        # 2. Junta URLs dos dois CDNs do JohnDrop (uploads folder +
        #    meucatalogofacil.com) — cada um pode ter fotos DIFERENTES do
        #    mesmo produto.
        # 3. Dedupe apenas por URL exato (não por CDN, nem por nome de arquivo,
        #    porque URLs diferentes = fotos diferentes).
        img_exts = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")

        def _is_real_image(u: str) -> bool:
            low = u.lower()
            if "/dashboard/" in low or "/product/" in low:
                return False
            if "user.png" in low or "avatar" in low or "/logo" in low:
                return False
            if "bling" in low and "icon" in low:  # placeholder do Bling
                return False
            base = low.split("?")[0].split("#")[0]
            return any(base.endswith(ext) for ext in img_exts)

        cleaned = [u for u in result if _is_real_image(u)]

        # Dedupe por URL exato — NÃO por CDN, para não perder fotos
        seen = set()
        final: list = []
        for u in cleaned:
            if u not in seen:
                seen.add(u)
                final.append(u)
        final = final[:15]  # limite razoável de fotos por produto

        try:
            await add_log(
                "info",
                f"Imagens extraídas do JohnDrop: {len(final)} "
                f"(brutas={len(result)}, após limpeza={len(cleaned)})",
            )
        except Exception:
            pass
        return final
    except Exception as e:
        try:
            await add_log("warning", f"Falha ao ler imagens: {e}")
        except Exception:
            pass
        return []


async def _read_product_description(page) -> str:
    """Read the raw product description from JohnDrop (textarea or contenteditable)."""
    try:
        desc = await page.evaluate(
            """
            () => {
                // Try common selectors for the description
                const selectors = [
                    'textarea[name="description"]',
                    'textarea[name="descricao"]',
                    'textarea#description',
                    'textarea[placeholder*="Descrição"]',
                    'textarea[placeholder*="descricao"]',
                    '[contenteditable="true"]',
                ];
                for (const sel of selectors) {
                    const el = document.querySelector(sel);
                    if (el) {
                        const val = el.value || el.innerText || '';
                        if (val.trim().length > 20) return val.trim();
                    }
                }
                // Find the section labelled "DESCRIÇÃO DO PRODUTO" and grab nearby textarea
                const headers = Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,label,div'));
                const header = headers.find(h => (h.innerText || '').toUpperCase().includes('DESCRIÇÃO DO PRODUTO') || (h.innerText || '').toUpperCase().includes('DESCRICAO'));
                if (header) {
                    let p = header.parentElement;
                    for (let i = 0; i < 4 && p; i++) {
                        const ta = p.querySelector('textarea, [contenteditable="true"]');
                        if (ta) return (ta.value || ta.innerText || '').trim();
                        p = p.parentElement;
                    }
                }
                return '';
            }
            """
        )
        return desc or ""
    except Exception:
        return ""


def _parse_brl_number(text: str) -> float:
    """Parse a price string handling both BR ('21,99' or '1.234,56') and EN ('21.99') formats."""
    if not text:
        return 0.0
    text = text.strip().replace("R$", "").replace(" ", "")
    if "," in text:
        # Brazilian format: 1.234,56 -> 1234.56
        text = text.replace(".", "").replace(",", ".")
    # else: assume already in English/decimal format with '.'
    try:
        return float(text)
    except Exception:
        return 0.0


async def _submit_product(page, cleaned_title: str, sale_price: int, raw_title: str) -> bool:
    """Click the green 'Criar Produto' button and wait for the post-submit redirect to settle."""
    try:
        clicked = False
        for sel in [
            'button:has-text("Criar Produto")',
            'button.btn-success:has-text("Criar")',
            'button[type="submit"]:has-text("Criar")',
        ]:
            btn = await page.query_selector(sel)
            if btn:
                await btn.scroll_into_view_if_needed()
                await btn.click()
                clicked = True
                break
        if not clicked:
            await add_log("error", "Botão 'Criar Produto' não encontrado", raw_title=raw_title)
            return False

        # Quick check (3s) for JohnDrop's duplicate-SKU / validation error toast/banner
        # so we can short-circuit instead of waiting 45s for a redirect that won't happen.
        await page.wait_for_timeout(2500)
        try:
            dup_text = await page.evaluate(
                """() => {
                    const sels = ['.toast', '.alert-danger', '.swal2-popup', '.notyf__message',
                                  '[role="alert"]', '.error-message', '.invalid-feedback'];
                    for (const s of sels) {
                        const els = document.querySelectorAll(s);
                        for (const el of els) {
                            const t = (el.innerText || '').trim();
                            if (!t) continue;
                            if (/sku|c[óo]digo|j[áa]\\s+(cadastrad|exist|registrad)|duplicad|conflito/i.test(t)) {
                                return t.slice(0, 240);
                            }
                        }
                    }
                    return null;
                }"""
            )
        except Exception:
            dup_text = None
        if dup_text:
            await add_log(
                "warning",
                f"SKU já cadastrado/duplicado no JohnDrop — pulando: {dup_text}",
                raw_title=raw_title,
                cleaned_title=cleaned_title,
            )
            # Try to navigate back to the listing so the bot can continue with next item
            try:
                await page.goto(JOHNDROP_CATALOG_URL, wait_until="domcontentloaded", timeout=20000)
                await page.wait_for_timeout(1500)
            except Exception:
                pass
            return False

        # Wait for the redirect away from /createv2 to settle (avoids ERR_ABORTED on next goto).
        # Faz em passos curtos para o botão Parar não ficar preso 45s.
        import time as _time
        deadline = _time.monotonic() + 45
        while _time.monotonic() < deadline and not _stopped():
            try:
                done = await page.evaluate("() => !window.location.pathname.includes('createv2')")
                if done:
                    break
            except Exception:
                pass
            await asyncio.sleep(0.5)
        if _stopped():
            return False
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:
            pass
        await page.wait_for_timeout(1500)

        await add_log(
            "success",
            f"Cadastrado: {cleaned_title}",
            raw_title=raw_title,
            cleaned_title=cleaned_title,
            sale_price=sale_price,
        )
        return True
    except Exception as e:
        await add_log("error", f"Falha ao submeter: {e}", raw_title=raw_title)
        return False


async def _process_one_product(page, dry_run: bool, seen_skus: set) -> bool:
    """Process the next pending product card. Returns True if a card was found and handled.
    Tracks already-processed cards (by href) so dry-run doesn't revisit same product."""
    buttons = await page.query_selector_all(CARD_SELECTOR)
    if not buttons:
        await add_log("info", "Nenhum produto pendente encontrado nesta página")
        return False

    # Pick the first card whose target URL (createv2/<id>) hasn't been processed yet
    chosen = None
    for btn in buttons:
        try:
            href = await btn.get_attribute("href") or ""
        except Exception:
            href = ""
        if href and href in seen_skus:
            continue
        chosen = btn
        if href:
            seen_skus.add(href)
        break

    if chosen is None:
        await add_log("info", "Não há mais produtos NOVOS nesta página")
        return False

    try:
        async with page.expect_navigation(wait_until="domcontentloaded", timeout=60000):
            await chosen.click()
    except Exception as e:
        await add_log("error", f"Erro ao abrir produto: {e}")
        robot.failed += 1
        robot.processed += 1
        return True

    if _stopped():
        return False

    # 1. Select the TotyShop-Bling integration
    await _select_integration(page)

    # 2. Read raw title + cost
    raw_title, cost = await _read_product_fields(page)
    robot.current_product = raw_title[:60]

    # 2b. Read raw description (used later for Bling enrichment)
    raw_description = await _read_product_description(page)
    raw_images = await _read_product_images(page)

    # 3. Clean SKU (only letters, digits, hyphen)
    sku = await _clean_sku_field(page)
    if sku:
        seen_skus.add(sku)

    # 4. Lookup sale price
    price = await lookup_price(cost)
    if not price.found:
        await add_log("error", f"Preço não encontrado para custo {cost}", raw_title=raw_title)
        robot.failed += 1
        robot.processed += 1
        await _open_catalog(page)
        return True

    # 5. Clean title and fill (use the cleaned SKU as preferred code if present)
    cleaned = clean_title(raw_title, preferred_code=sku)
    await page.fill('input[name="name"], input#name', cleaned["cleaned"])

    # 6. Fill sale price
    price_ok = await _fill_sale_price(page, price.sale_price_int)
    if not price_ok:
        await add_log("error", "Não foi possível preencher o campo 'Preço de Venda'", raw_title=raw_title)
        robot.failed += 1
        robot.processed += 1
        await _open_catalog(page)
        return True

    # 7. Submit (or just log if dry-run)
    submitted_ok = False
    if dry_run:
        await add_log(
            "info",
            f"[DRY-RUN] Pronto: {cleaned['cleaned']} | SKU: {sku} | Preço: {price.sale_price_int}",
            raw_title=raw_title,
            cleaned_title=cleaned["cleaned"],
            sale_price=price.sale_price_int,
        )
        robot.success += 1
        submitted_ok = True
    elif await _submit_product(page, cleaned["cleaned"], price.sale_price_int, raw_title):
        robot.success += 1
        submitted_ok = True
        # Extract JohnDrop product ID from the URL (.../createv2/<id>) BEFORE leaving the page
        johndrop_id = None
        try:
            m = re.search(r"/createv2/(\d+)", page.url or "")
            if m:
                johndrop_id = m.group(1)
        except Exception:
            johndrop_id = None
        # ARQUITETURA: o robô JohnDrop SÓ cadastra. NÃO dispara enriquecimento
        # imediatamente — JohnDrop sincroniza com Bling de forma assíncrona
        # (5-15 min) e durante esse período o produto fica sem imagens/estoque.
        # Em vez disso, salvamos o SKU em `enrich_pending` e um worker periódico
        # detecta quando o produto está completo no Bling e dispara o enriquecimento.
        if sku:
            try:
                from db import db as _db
                from datetime import datetime, timezone
                await _db.enrich_pending.update_one(
                    {"sku": sku},
                    {"$set": {
                        "sku": sku,
                        "raw_title": cleaned["cleaned"],
                        "raw_description": raw_description,
                        "johndrop_id": johndrop_id,
                        "cost": cost,
                        "images": raw_images,
                        "status": "pending",
                        "queued_at": datetime.now(timezone.utc).isoformat(),
                        "attempts": 0,
                    }},
                    upsert=True,
                )
                await add_log(
                    "info",
                    f"Produto {sku} cadastrado na JohnDrop. Aguardando sync→Bling. "
                    "Worker vai enriquecer automaticamente quando estiver completo.",
                )
            except Exception as e:
                await add_log("warning", f"Falhou ao agendar enriquecimento de {sku}: {e}")
    else:
        robot.failed += 1

    robot.processed += 1

    # Pause after a real successful cadastro to give JohnDrop time to settle
    if submitted_ok and not dry_run and not _stopped():
        robot.current_product = f"⏸ Aguardando {DELAY_BETWEEN_PRODUCTS_S}s antes do próximo..."
        await add_log("info", f"Pausa de {DELAY_BETWEEN_PRODUCTS_S}s antes do próximo cadastro")
        await _interruptible_sleep(DELAY_BETWEEN_PRODUCTS_S)

    if _stopped():
        return True

    # Always re-apply the filter via dropdown + search button so cadastered products
    # are removed from the list. Just navigating via URL is NOT enough.
    await _open_catalog(page)
    await _interruptible_sleep(1.0)
    return True


async def _run_playwright(username: str, password: str, max_products: int, dry_run: bool):
    """Playwright automation orchestrator against app.jonhdrop.com.br"""
    from playwright.async_api import async_playwright
    from chromium_runtime import launch_chromium

    async with async_playwright() as pw:
        launch_args = ["--no-sandbox", "--disable-dev-shm-usage"]
        try:
            browser = await asyncio.wait_for(
                launch_chromium(pw, headless=True, args=launch_args, timeout=30000),
                timeout=40,
            )
        except Exception as launch_exc:
            await add_log("warning", f"Navegador invisível falhou ({str(launch_exc)[:100]}). Tentando janela visível...")
            browser = await asyncio.wait_for(
                launch_chromium(pw, headless=False, args=launch_args, timeout=30000),
                timeout=40,
            )
        context = None
        try:
            context = await browser.new_context(viewport={"width": 1366, "height": 900})
            context.set_default_timeout(30000)
            context.set_default_navigation_timeout(45000)
            page = await context.new_page()

            if _stopped():
                await add_log("warning", "Robô interrompido antes do login")
                return
            if not await _login_johndrop(page, username, password):
                robot.state = "error"
                robot.message = "Login falhou"
                return
            if _stopped():
                await add_log("warning", "Robô interrompido após o login")
                return

            await _open_catalog(page)

            seen_skus: set = set()
            processed_count = 0
            while processed_count < max_products:
                if robot.stop_flag:
                    await add_log("warning", "Robô interrompido")
                    break
                if robot.llm_budget_exhausted:
                    await add_log(
                        "warning",
                        "🛑 Saldo/limite da chave de IA esgotado — robô parado para evitar gastos extras. "
                        "Verifique o provedor em Configurações → Inteligência Artificial e use 'Enriquecer em Lote' para reprocessar.",
                    )
                    break
                try:
                    found = await _process_one_product(page, dry_run, seen_skus)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await add_log("error", f"Erro ao processar produto: {str(exc)[:180]}")
                    robot.failed += 1
                    robot.processed += 1
                    processed_count += 1
                    if _stopped():
                        break
                    try:
                        await _open_catalog(page)
                    except Exception as nav_exc:
                        await add_log("error", f"Não foi possível voltar ao catálogo: {str(nav_exc)[:120]}")
                        break
                    continue
                if not found:
                    break
                processed_count += 1
        finally:
            try:
                if context is not None:
                    await asyncio.wait_for(context.close(), timeout=10)
            except Exception:
                pass
            try:
                await asyncio.wait_for(browser.close(), timeout=15)
            except Exception:
                pass
            if robot.state == "running":
                robot.state = "idle"
            await add_log(
                "info",
                f"Robô finalizado. Processados={robot.processed} Sucesso={robot.success} Falhas={robot.failed}",
            )


def _bot_task_done(task) -> None:
    """Garante que o estado nunca fique preso em 'running' se a task morrer."""
    try:
        exc = task.exception() if not task.cancelled() else None
    except Exception:
        exc = None
    if robot.state == "running":
        if exc is not None:
            robot.state = "error"
            robot.message = str(exc)[:200]
        else:
            robot.state = "idle"
    if robot.finished_at is None:
        robot.finished_at = datetime.now(timezone.utc)
    if robot.task is task:
        robot.task = None


async def start_bot(max_products: int = 10, dry_run: bool = True):
    if robot.state == "running":
        raise ValueError("Robô já está em execução")
    # Reset e marca como running ANTES de criar a task (evita dois cliques
    # simultâneos iniciarem duas execuções e o stop imediato ser perdido).
    robot.reset()
    robot.state = "running"
    robot.started_at = datetime.now(timezone.utc)
    try:
        task = asyncio.create_task(run_bot(max_products=max_products, dry_run=dry_run))
    except Exception:
        robot.state = "error"
        raise
    robot.task = task
    task.add_done_callback(_bot_task_done)


async def stop_bot():
    was_running = robot.state == "running"
    robot.stop_flag = True
    task = robot.task
    if was_running and task is not None and not task.done():
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)
            except BaseException:
                pass
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
    if task is not None and task.done():
        robot.task = None
    if robot.state == "running":
        robot.state = "idle"
    if robot.finished_at is None:
        robot.finished_at = datetime.now(timezone.utc)
    await add_log("warning", "Sinal de parada enviado ao robô" if was_running else "Robô já estava parado")


# expose helper used from API
async def save_johndrop_credentials(username: str, password: str):
    await _save_credentials(username, password)


async def get_johndrop_credentials():
    return await _get_credentials()
