"""FastAPI server for TotyShop Automation."""
import html as html_module
import json
import os
import secrets
from typing import List, Optional
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta

from fastapi import FastAPI, APIRouter, UploadFile, File, HTTPException, Body, Query, Request
from fastapi.responses import FileResponse, RedirectResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from urllib.parse import urlencode

ROOT_DIR = Path(__file__).parent
PROJECT_ROOT = ROOT_DIR.parent

# A prévia original mantém as variáveis protegidas na raiz do projeto.  O
# arquivo local de backend continua sendo aceito apenas para chaves ausentes;
# variáveis injetadas pelo host e valores da raiz sempre têm prioridade.
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv(ROOT_DIR / ".env", override=False)

from db import db, init_indexes
from models import (
    TitleCleanRequest, TitleCleanResponse, PriceLookupResponse,
    JohnDropCreds, RobotJobConfig, RobotStatusResponse, DashboardStats,
)
from title_cleaner import clean_title
import pricing_service
import bling_service
import robot_service
import johndrop_bot
import shopee_bot
from llm_cleaner import llm_clean_title
import bling_enrichment
import bulk_enrichment
from social_service import router as social_router
from social_ad_service import router as social_ad_router
from social_scheduler import router as social_scheduler_router, start_scheduler
from pinterest_service import router as pinterest_router
from social_onboarding import router as social_onboarding_router
from youtube_service import router as youtube_router
from enrichment_tracker import router as enrichment_tracker_router
from enrich_worker import router as enrich_worker_router, start_worker as start_enrich_worker
from image_proxy import router as image_proxy_router
from diag_service import router as diag_router
import stock_sync
import stock_sync_bot
import johndrop_export
import review_service
import admin_service
import category_mapping
import category_mapping_bot
import bling_image_cleaner
import bling_image_export
import image_maintenance
import bling_files_bot
import shopee_official_adapter


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
logger = logging.getLogger(__name__)


app = FastAPI(title="TotyShop Automation")
api = APIRouter(prefix="/api")


@app.on_event("shutdown")
async def _shutdown_local_db() -> None:
    try:
        from db import stop_local_persistence
        stop_local_persistence()
    except Exception as e:
        logger.warning(f"banco local (shutdown): {e}")


@app.on_event("startup")
async def _startup() -> None:
    try:
        from db import start_local_persistence, local_db_info
        start_local_persistence()
        if local_db_info()["local_mode"]:
            logger.info("Banco local (sem MongoDB): %s", local_db_info())
    except Exception as e:
        logger.warning(f"banco local: {e}")
    try:
        await init_indexes()
    except Exception as e:
        logger.warning(f"index init: {e}")
    # Restaura chaves de IA salvas no MongoDB para o secrets_store local
    # antes de subir os workers (evita perda das chaves em deploys na Railway).
    try:
        restored_ai = await admin_service.hydrate_ai_keys_from_db()
        if restored_ai:
            logger.info("Chaves de IA restauradas do MongoDB: %s", ", ".join(sorted(restored_ai.keys())))
        requeued_ai = await admin_service.requeue_waiting_ai(only_missing_key=True)
        if requeued_ai:
            logger.info("Enrich worker: %d item(ns) aguardando chave de IA reenfileirados.", requeued_ai)
    except Exception as e:
        logger.warning(f"ai keys hydrate failed: {e}")
    # Auto-install Chromium if missing (container may be reset between deploys).
    # The browser download is deliberately asynchronous: managed builders can
    # finish the panel image quickly, while the already-running app prepares
    # Chromium without blocking its health check.
    async def _prepare_chromium_bg() -> None:
        try:
            if not johndrop_bot._find_chromium_binary():
                logger.warning("Chromium ausente — preparando em segundo plano...")
                ready = await johndrop_bot._ensure_chromium_installed()
                logger.info("Chromium %s", "pronto" if ready else "não pôde ser preparado")
            else:
                logger.info("Chromium pronto: %s", johndrop_bot._find_chromium_binary())
        except Exception as e:
            logger.warning("chromium auto-install skipped: %s", e)

    # Boot the social ad scheduler (peak-hour publisher)
    try:
        start_scheduler()
        logger.info("Social ad scheduler started")
    except Exception as e:
        logger.warning(f"scheduler start failed: {e}")
    # Boot the enrich worker (watches JohnDrop→Bling sync)
    try:
        start_enrich_worker()
        logger.info("Enrich worker started")
    except Exception as e:
        logger.warning(f"enrich worker start failed: {e}")
    try:
        image_maintenance.start_worker()
        logger.info("Image maintenance worker started")
    except Exception as e:
        logger.warning(f"image maintenance worker start failed: {e}")
    async def _load_prices_bg() -> None:
        import asyncio as _sleep
        await _sleep.sleep(2)
        try:
            logger.info("Carregando tabela de preços sozinha...")
            res = await pricing_service.ensure_table()
            if res.get("imported"):
                logger.info("Tabela de preços carregada: %s linhas (%s)", res["imported"], res.get("source") or "arquivo")
            elif res.get("skipped"):
                logger.info("Tabela de preços já estava pronta")
            else:
                logger.warning("Tabela de preços não entrou: %s", (res.get("errors") or ["sem arquivo"])[:3])
        except Exception as e:
            logger.warning("tabela de preços no startup: %s", e)

    import asyncio as _aio
    _aio.create_task(_prepare_chromium_bg())
    _aio.create_task(_load_prices_bg())
    _aio.create_task(_stock_schedule_loop())


@api.get("/")
async def root() -> dict:
    return {"app": "TotyShop Automation", "version": "0.1"}


@app.get("/healthz", include_in_schema=False)
async def healthz() -> JSONResponse:
    """Liveness probe for the reverse proxy and container platform.

    It intentionally does not query MongoDB or Chromium: a platform should
    only restart this process when FastAPI itself is not responding. The
    authenticated ``/api/system/ready`` endpoint remains the detailed
    operational readiness check for the panel.
    """
    return JSONResponse(
        {"status": "ok", "service": "totyshop", "time": datetime.now(timezone.utc).isoformat()},
        headers={"Cache-Control": "no-store"},
    )


@api.get("/system/chromium-status")
async def system_chromium_status() -> dict:
    """Returns whether Playwright Chromium is installed & ready. Used by the UI
    to disable the 'Iniciar Robô (REAL)' button when the browser isn't ready."""
    return johndrop_bot.chromium_status()


@api.get("/system/ready")
async def system_ready() -> dict:
    """What the robot actually needs before it can cadastre."""
    jd = await johndrop_bot.get_johndrop_credentials()
    bling = await bling_service.status()
    try:
        pricing_rows = await db.pricing.count_documents({})
    except Exception:
        pricing_rows = 0
    cr = johndrop_bot.chromium_status()
    johndrop_ok = bool(jd and jd.get("username"))
    bling_ok = bool(bling.get("connected"))
    chromium_ok = bool(cr.get("installed"))
    table_ok = pricing_rows > 0
    return {
        "johndrop": johndrop_ok,
        "johndrop_username": (jd or {}).get("username") or "",
        "bling": bling_ok,
        "pricing_rows": pricing_rows,
        "chromium": chromium_ok,
        "chromium_path": cr.get("path") or "",
        "can_test": johndrop_ok,
        "can_cadastre": johndrop_ok and table_ok and chromium_ok,
        "can_enrich": bling_ok,
        "can_stock": johndrop_ok and bling_ok and chromium_ok,
    }


@api.post("/system/install-chromium")
async def system_install_chromium() -> dict:
    """Trigger a background Chromium install. Idempotent — returns immediately."""
    import subprocess
    import sys
    status = johndrop_bot.chromium_status()
    if status["installed"]:
        return {"ok": True, "already_installed": True, "path": status["path"]}
    subprocess.Popen(
        [sys.executable, "-m", "playwright", "install", "chromium"],
        env=johndrop_bot.pw_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"ok": True, "installing": True}


# ---------- Title cleaner ----------
@api.post("/titles/clean", response_model=TitleCleanResponse)
async def clean_title_endpoint(payload: TitleCleanRequest) -> TitleCleanResponse:
    result = clean_title(payload.raw_title, preferred_code=payload.sku)
    if payload.use_llm_fallback:
        try:
            llm = await llm_clean_title(payload.raw_title, code_hint=result.get("code_used") or payload.sku)
            result["cleaned"] = llm
            result["length"] = len(llm)
            result["method"] = "llm"
        except Exception as e:
            logger.warning(f"LLM fallback falhou: {e}")
    return TitleCleanResponse(**result)


class BatchTitleRequest(BaseModel):
    items: list[TitleCleanRequest]


@api.post("/titles/clean/batch")
async def clean_titles_batch(payload: BatchTitleRequest) -> dict:
    out = []
    for item in payload.items:
        result = clean_title(item.raw_title, preferred_code=item.sku)
        out.append(result)
    return {"items": out}


# ---------- Pricing ----------
@api.post("/pricing/upload")
async def upload_pricing(file: UploadFile = File(...)) -> dict:
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(413, "Arquivo muito grande (>50MB)")
    res = await pricing_service.import_table(content, filename=file.filename or "")
    return res


@api.post("/pricing/load")
async def load_pricing() -> dict:
    """Baixa a planilha TotyShop (Google) ou lê Desktop/Downloads/data."""
    return await pricing_service.load_now()


@api.get("/pricing/lookup", response_model=PriceLookupResponse)
async def lookup_price_endpoint(cost: float = Query(...)) -> PriceLookupResponse:
    return await pricing_service.lookup_price(cost)


@api.get("/pricing/stats")
async def pricing_stats() -> dict:
    return await pricing_service.stats()


def _public_base(request: Request, origin: str | None = None) -> str:
    return bling_service.public_base_url(request, origin)


def _redirect_settings(app_base: str, **params: str) -> RedirectResponse:
    qs = urlencode({k: v for k, v in params.items() if v is not None})
    target = f"{app_base}/configuracoes"
    if qs:
        target = f"{target}?{qs}"
    return RedirectResponse(target)


# Short-lived tickets so the user can paste a small URL in a real Chrome tab.
# The Arena preview iframe cannot open pop-ups or navigate the parent window.
_OAUTH_TICKETS: dict[str, dict] = {}
_OAUTH_TICKET_TTL = timedelta(minutes=15)


def _purge_oauth_tickets() -> None:
    cutoff = datetime.now(timezone.utc) - _OAUTH_TICKET_TTL
    dead = [k for k, v in _OAUTH_TICKETS.items() if v.get("created_at", cutoff) < cutoff]
    for k in dead:
        _OAUTH_TICKETS.pop(k, None)


def _conectar_bling_html(authorize_url: str, copy_url: str, expired: bool = False) -> str:
    auth_js = json.dumps(authorize_url or "")
    copy_esc = html_module.escape(copy_url or "")
    title = "Link expirado" if expired else "Conectar Bling"
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title} — TotyShop</title>
<style>
  body {{ margin:0; font-family: system-ui, sans-serif; background:#FFF7ED; color:#1c1917; }}
  .box {{ max-width:640px; margin:48px auto; background:#fff; border:1px solid #FDBA74; border-radius:8px; padding:28px; }}
  h1 {{ margin:0 0 12px; color:#C2410C; font-size:22px; }}
  p {{ line-height:1.45; }}
  code {{ display:block; word-break:break-all; background:#FFF7ED; padding:12px; border:1px solid #FDBA74; margin:12px 0; }}
  button {{ background:#EA580C; color:#fff; border:0; padding:12px 18px; font-size:16px; cursor:pointer; border-radius:4px; }}
</style>
</head>
<body>
<div class="box">
  <h1 id="title">{'Este link expirou' if expired else 'Abrindo o login do Bling…'}</h1>
  <p id="help">{'Volte no TotyShop, clique em Conectar Bling e copie o novo endereço.' if expired else 'Se esta página não redirecionar, copie o endereço abaixo e cole numa nova guia do Chrome (o + no topo).'}</p>
  <code id="url">{copy_esc}</code>
  <button type="button" id="go">{'Voltar' if expired else 'Copiar endereço'}</button>
</div>
<script>
const AUTH = {auth_js};
const EXPIRED = {json.dumps(expired)};
const inIframe = window.top !== window.self;
const urlEl = document.getElementById('url');
const go = document.getElementById('go');
function copyUrl() {{
  const text = urlEl.textContent || '';
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(text);
  }} else {{
    const r = document.createRange(); r.selectNodeContents(urlEl);
    const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    try {{ document.execCommand('copy'); }} catch (e) {{}}
  }}
}}
if (!EXPIRED && !inIframe && AUTH) {{
  window.location.replace(AUTH);
}} else if (!EXPIRED && inIframe) {{
  document.getElementById('title').textContent = 'A Arena não abre o Bling neste quadro';
  document.getElementById('help').textContent = 'Clique no + no topo do Chrome (Nova guia), cole este endereço e aperte Enter:';
}}
go.addEventListener('click', function () {{
  if (EXPIRED) {{ history.back(); return; }}
  copyUrl();
  go.textContent = 'Copiado — cole na nova guia';
}});
urlEl.addEventListener('click', function () {{
  const r = document.createRange(); r.selectNodeContents(urlEl);
  const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
  copyUrl();
}});
</script>
</body>
</html>"""


# ---------- Bling OAuth ----------
@api.get("/bling/authorize-url")
async def bling_authorize_url(
    request: Request,
    next: str = "/configuracoes",
    origin: str | None = None,
) -> dict:
    base = _public_base(request, origin)
    url = await bling_service.build_authorize_url(next_path=next, app_base=base)
    _purge_oauth_tickets()
    ticket = secrets.token_urlsafe(8)
    _OAUTH_TICKETS[ticket] = {"url": url, "created_at": datetime.now(timezone.utc)}
    open_url = f"{base}/conectar-bling/{ticket}"
    return {
        "url": url,
        "open_url": open_url,
        "redirect_uri": bling_service.redirect_uri(base),
    }


@api.get("/bling/oauth-config")
async def bling_oauth_config(request: Request, origin: str | None = None) -> dict:
    return await bling_service.oauth_config(_public_base(request, origin))


@api.get("/bling/callback")
async def bling_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    state_data: dict = {}
    if state:
        try:
            state_data = bling_service.parse_state(state)
        except HTTPException:
            state_data = {}
    app_base = (
        (state_data.get("redirect_uri") or "").rsplit("/api/bling/callback", 1)[0]
        or _public_base(request)
    )
    if error:
        return _redirect_settings(app_base, bling_error=error)
    if not code or not state:
        return _redirect_settings(app_base, bling_error="missing_code")
    try:
        if not state_data:
            state_data = bling_service.parse_state(state)
        callback_uri = state_data.get("redirect_uri") or bling_service.redirect_uri(app_base)
        tokens = await bling_service.exchange_code(code, callback_uri=callback_uri)
        await bling_service.save_tokens(tokens)
        next_path = state_data.get("next") or "/configuracoes"
        if not str(next_path).startswith("/"):
            next_path = "/configuracoes"
        return RedirectResponse(f"{app_base}{next_path}?bling=connected")
    except HTTPException as he:
        detail = he.detail if isinstance(he.detail, str) else str(he.detail)
        return _redirect_settings(app_base, bling_error=bling_service.friendly_oauth_error(detail))
    except Exception as e:
        return _redirect_settings(app_base, bling_error=bling_service.friendly_oauth_error(str(e)))


@api.get("/bling/status")
async def bling_status() -> dict:
    return await bling_service.status()


@api.get("/bling/ping")
async def bling_ping() -> dict:
    return await bling_service.ping()


@api.post("/bling/disconnect")
async def bling_disconnect_ep() -> dict:
    await bling_service.disconnect()
    return {"ok": True}


class BlingAppCreds(BaseModel):
    client_id: str
    client_secret: str = ""


@api.post("/settings/bling-app")
async def set_bling_app_creds(creds: BlingAppCreds) -> dict:
    return await bling_service.save_bling_app_creds(creds.client_id, creds.client_secret)


@api.get("/bling/products")
async def bling_list_products(pagina: int = 1, limite: int = 20) -> dict:
    resp = await bling_service.bling_request("GET", "/produtos", params={"pagina": pagina, "limite": limite})
    if resp.status_code >= 400:
        raise HTTPException(resp.status_code, resp.text)
    return resp.json()


@api.get("/bling/categories")
async def bling_categories() -> dict:
    resp = await bling_service.bling_request("GET", "/categorias/produtos")
    if resp.status_code >= 400:
        raise HTTPException(resp.status_code, resp.text)
    return resp.json()


# ---------- Settings ----------
@api.post("/settings/johndrop")
async def set_johndrop_creds(creds: JohnDropCreds) -> dict:
    await johndrop_bot.save_johndrop_credentials(creds.username, creds.password)
    return {"ok": True}


@api.get("/settings/johndrop")
async def get_johndrop_creds_status() -> dict:
    creds = await johndrop_bot.get_johndrop_credentials()
    if not creds:
        return {"configured": False}
    return {"configured": True, "username": creds.get("username")}


# ---------- Brand settings (item 4) ----------
class BrandSettings(BaseModel):
    mode: str  # "fabricante" | "loja"
    store_name: str  # nome da loja (o "____" preenchido pelo usuário)


@api.get("/settings/brand")
async def get_brand_settings() -> dict:
    doc = await db.settings.find_one({"key": "brand_settings"}, {"_id": 0})
    val = (doc or {}).get("value") or {}
    return {
        "mode": val.get("mode", "fabricante"),
        "store_name": val.get("store_name", ""),
    }


@api.post("/settings/brand")
async def save_brand_settings(req: BrandSettings) -> dict:
    if req.mode not in ("fabricante", "loja"):
        raise HTTPException(400, "modo inválido (use 'fabricante' ou 'loja')")
    await db.settings.update_one(
        {"key": "brand_settings"},
        {"$set": {"key": "brand_settings", "value": {
            "mode": req.mode,
            "store_name": req.store_name.strip(),
        }}},
        upsert=True,
    )
    return await get_brand_settings()



# ---------- JohnDrop Robot ----------
class CatalogReviewRequest(BaseModel):
    """Read-only supplier catalog lookup; it never submits a product."""
    identifier: str = Field(min_length=1, max_length=160)


@api.post("/robot/start", response_model=RobotStatusResponse)
async def robot_start(cfg: RobotJobConfig = Body(default_factory=RobotJobConfig)) -> RobotStatusResponse:
    if robot_service.robot.state == "running":
        raise HTTPException(400, "Robô já está em execução")
    creds = await johndrop_bot.get_johndrop_credentials()
    if not creds or not creds.get("username"):
        raise HTTPException(400, "Salve o e-mail e a senha da JohnDrop em Configurações")
    if not cfg.dry_run:
        cr = johndrop_bot.chromium_status()
        if not cr.get("installed"):
            raise HTTPException(400, "Chromium não está pronto. Clique em Instalar Chromium nesta tela.")
        n = await db.pricing.count_documents({})
        if n == 0:
            raise HTTPException(400, "Importe a tabela de preços (Excel na pasta data ou pelo botão na Tabela de Preços)")
    await johndrop_bot.start_bot(max_products=cfg.max_products, dry_run=cfg.dry_run)
    return RobotStatusResponse(**robot_service.robot.to_dict())


@api.post("/robot/stop")
async def robot_stop() -> dict:
    await johndrop_bot.stop_bot()
    return {"ok": True}


@api.get("/robot/status", response_model=RobotStatusResponse)
async def robot_status() -> RobotStatusResponse:
    return RobotStatusResponse(**robot_service.robot.to_dict())


@api.get("/robot/logs")
async def robot_logs(limit: int = 100, bot: Optional[str] = None) -> list:
    # No filter keeps the legacy API behavior. The JohnDrop UI now explicitly
    # requests its own stream so the independent TrimPro messages do not mix in.
    return await robot_service.get_logs(limit, bot=bot)


@api.post("/robot/logs/clear")
async def robot_logs_clear() -> dict:
    # Preserve the legacy endpoint behavior for external callers.
    await robot_service.clear_logs()
    return {"ok": True}


@api.post("/robot/integration-diagnostic")
async def johndrop_integration_diagnostic() -> dict:
    """Read one JohnDrop form's integration controls without a cadastro."""
    return await johndrop_bot.diagnose_integration_controls()


@api.post("/robot/submission-review/check")
async def johndrop_submission_review_check(req: CatalogReviewRequest) -> dict:
    """Read only JohnDrop's pending catalog to inspect a past silent click."""
    return await johndrop_bot.inspect_catalog_review(req.identifier)


# ---------- Shopee Robot ----------
@api.get("/shopee/status", response_model=RobotStatusResponse)
async def shopee_status() -> RobotStatusResponse:
    return RobotStatusResponse(**shopee_bot.shopee_robot.to_dict())


@api.post("/shopee/start", response_model=RobotStatusResponse)
async def shopee_start(cfg: RobotJobConfig = Body(default_factory=RobotJobConfig)) -> RobotStatusResponse:
    if shopee_bot.shopee_robot.state == "running":
        raise HTTPException(400, "Robô Shopee já está em execução")
    await shopee_bot.start_bot(max_products=cfg.max_products, dry_run=cfg.dry_run)
    return RobotStatusResponse(**shopee_bot.shopee_robot.to_dict())


@api.post("/shopee/stop")
async def shopee_stop() -> dict:
    await shopee_bot.stop_bot()
    return {"ok": True}


@api.get("/shopee/creds")
async def shopee_creds_status() -> dict:
    return await shopee_bot.get_shopee_credentials_status()


# ---------- Shopee Open Platform oficial (OAuth isolado) -------------------
_SHOPEE_OAUTH_STATES: dict[str, datetime] = {}
SHOPEE_DEFAULT_REDIRECT_URI = (
    "https://bling-product-robot-production-c69bac49.up.railway.app/api/shopee/official/callback"
)


@api.get("/shopee/official/authorize-url")
async def shopee_official_authorize_url(request: Request) -> dict:
    """Gera o link oficial de autorização; não abre o navegador nem publica produto."""
    partner_raw = os.environ.get("SHOPEE_PARTNER_ID", "2085556").strip()
    if not partner_raw.isdigit():
        raise HTTPException(503, "SHOPEE_PARTNER_ID não está configurado")
    redirect_uri = os.environ.get("SHOPEE_REDIRECT_URI", "").strip() or SHOPEE_DEFAULT_REDIRECT_URI
    state = secrets.token_urlsafe(32)
    _SHOPEE_OAUTH_STATES[state] = datetime.now(timezone.utc)
    # Mantém somente estados recentes em memória.
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
    for key, created in list(_SHOPEE_OAUTH_STATES.items()):
        if created < cutoff:
            _SHOPEE_OAUTH_STATES.pop(key, None)
    return {
        "ok": True,
        "locked": True,
        "write_enabled": False,
        "redirect_uri": redirect_uri,
        "authorize_url": shopee_official_adapter.build_authorization_url_from_values(
            int(partner_raw), redirect_uri, state
        ),
        "message": "A autorização apenas vincula a loja. O cadastro e a sincronização continuam bloqueados.",
    }


@api.get("/shopee/official/callback")
async def shopee_official_callback(
    request: Request,
    code: str | None = None,
    shop_id: int | None = None,
    state: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Recebe o retorno OAuth; troca tokens somente após autorização explícita."""
    if error:
        return HTMLResponse(f"<h2>Autorização Shopee não concluída</h2><p>{html_module.escape(error)}</p>", status_code=400)
    if not code or not shop_id or not state or state not in _SHOPEE_OAUTH_STATES:
        return HTMLResponse("<h2>Retorno Shopee inválido ou expirado</h2><p>Gere um novo link no painel.</p>", status_code=400)
    _SHOPEE_OAUTH_STATES.pop(state, None)
    try:
        # Alguns redirecionamentos OAuth chegam com '+' decodificado como
        # espaço; preservar o código original evita falso invalid_code.
        code = code.replace(" ", "+")
        partner_raw = os.environ.get("SHOPEE_PARTNER_ID", "2085556").strip()
        partner_key = os.environ.get("SHOPEE_PARTNER_KEY", "").strip()
        redirect_uri = os.environ.get("SHOPEE_REDIRECT_URI", "").strip() or SHOPEE_DEFAULT_REDIRECT_URI
        if not partner_raw.isdigit() or not partner_key:
            raise ValueError("Configure SHOPEE_PARTNER_KEY no ambiente do painel")
        config = shopee_official_adapter.ShopeeOfficialConfig(
            partner_id=int(partner_raw), partner_key=partner_key, redirect_uri=redirect_uri
        )
        client = shopee_official_adapter.ShopeeOfficialClient(config)
        token_data = await client.exchange_authorization_code(code, shop_id)
        import secrets_store
        secrets_store.write("shopee_official", {"shop_id": shop_id, **token_data})
        return HTMLResponse("<h2>Shopee autorizada</h2><p>A loja foi vinculada. A sincronização continua bloqueada até os testes seguros.</p>")
    except Exception as exc:
        logger.exception("Shopee OAuth callback failed")
        return HTMLResponse(
            "<h2>Autorização recebida, mas o token não foi salvo</h2>"
            f"<p>Configure as credenciais da API no ambiente do painel e gere um novo link. Detalhe: {html_module.escape(str(exc)[:180])}</p>",
            status_code=503,
        )


# ---------- Bling Enrichment ----------
class EnrichRequest(BaseModel):
    sku: str
    raw_title: str
    raw_description: str = ""
    johndrop_id: Optional[str] = None
    cost: Optional[float] = None
    images: Optional[list] = None


@api.post("/bling/enrich")
async def bling_enrich_endpoint(payload: EnrichRequest) -> dict:
    """Manually trigger enrichment for a SKU."""
    st = await bling_service.status()
    if not st.get("connected"):
        raise HTTPException(400, "Conecte o Bling em Configurações antes de enriquecer")
    result = await bling_enrichment.enrich_product_by_sku(
        payload.sku, payload.raw_title, payload.raw_description,
        johndrop_id=payload.johndrop_id, cost=payload.cost, images=payload.images,
        wait_for_product=False,
    )
    if result.get("ok"):
        post = await bling_enrichment.run_post_enrichment_actions(payload.sku, result)
        result["stock_sync_after_enrichment"] = post.get("stock_sync")
        result["image_archive"] = post.get("image_archive")
    return result


class EnrichBySkuRequest(BaseModel):
    sku: str


@api.post("/bling/enrich-by-sku")
async def bling_enrich_by_sku_endpoint(payload: EnrichBySkuRequest) -> dict:
    """Enrich an existing Bling product using only its SKU."""
    sku = (payload.sku or "").strip()
    if not sku:
        raise HTTPException(400, "Informe o SKU do produto existente no Bling")

    st = await bling_service.status()
    if not st.get("connected"):
        raise HTTPException(400, "Conecte o Bling em Configurações antes de enriquecer")

    product = await bling_enrichment.find_bling_product_by_sku(sku, max_attempts=2)
    if not product:
        return {"ok": False, "reason": "Produto não encontrado no Bling para este SKU", "sku": sku}

    full = await bling_enrichment._fetch_bling_product_full(product.get("id")) or product
    result = await bling_enrichment.enrich_product_by_sku(
        sku,
        (full.get("nome") or product.get("nome") or "").strip(),
        (full.get("descricao") or "").strip(),
        wait_for_product=False,
    )
    if result.get("ok"):
        post = await bling_enrichment.run_post_enrichment_actions(sku, result)
        result["stock_sync_after_enrichment"] = post.get("stock_sync")
        result["image_archive"] = post.get("image_archive")
    return result


class RawDescriptionRequest(BaseModel):
    sku: str
    raw_description: str
    raw_title: Optional[str] = ""


@api.post("/bling/raw-description")
async def save_raw_description(payload: RawDescriptionRequest) -> dict:
    """Allow the user to manually save a raw JohnDrop description for an
    existing Bling product, so bulk re-enrichment can re-create its variations.
    Especially useful for products imported before the persistence layer existed.
    """
    sku = payload.sku.strip()
    if not sku or len(payload.raw_description) < 30:
        raise HTTPException(400, "SKU e raw_description (>= 30 chars) obrigatórios")
    from datetime import datetime as _dt, timezone as _tz
    await db.product_raw.update_one(
        {"sku": sku},
        {"$set": {
            "sku": sku,
            "raw_title": payload.raw_title or "",
            "raw_description": payload.raw_description,
            "updated_at": _dt.now(_tz.utc).isoformat(),
            "source": "manual",
        }},
        upsert=True,
    )
    return {"ok": True, "sku": sku, "length": len(payload.raw_description)}


@api.get("/bling/raw-description/{sku}")
async def get_raw_description(sku: str) -> dict:
    doc = await db.product_raw.find_one({"sku": sku}, {"_id": 0})
    if not doc:
        return {"sku": sku, "exists": False}
    return {"sku": sku, "exists": True, **doc}


@api.delete("/bling/raw-description/{sku}")
async def delete_raw_description(sku: str) -> dict:
    """Remove a persisted raw_description (useful for cleaning up test data)."""
    r = await db.product_raw.delete_one({"sku": sku})
    return {"ok": True, "deleted": r.deleted_count}


@api.get("/bling/enrichment/logs")
async def bling_enrichment_logs(limit: int = 100) -> list:
    return await bling_enrichment.get_enrichment_logs(limit)


@api.get("/bling/enrichment/stats")
async def bling_enrichment_stats() -> dict:
    return await bling_enrichment.get_enrichment_stats()


# ---------- Bling Variations ----------
class VariationsRequest(BaseModel):
    sku: str
    variations: list[str]
    total_stock: int = 0
    image_urls: Optional[list[str]] = None


@api.post("/bling/variations")
async def bling_create_variations(payload: VariationsRequest) -> dict:
    """Manually create color/size variations on an existing Bling parent product.
    Distributes total_stock equally between children (Regra de Distribuição Balanceada).
    If image_urls is given, each child variation receives a copy of those images."""
    import bling_variations as bv
    if not payload.sku or not payload.variations:
        raise HTTPException(400, "Informe sku e lista de variações")
    result = await bv.find_and_create(
        payload.sku, payload.variations, payload.total_stock,
        parent_images=payload.image_urls,
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("reason", "falhou"))
    return result


class FixVariationsRequest(BaseModel):
    sku: Optional[str] = None
    product_id: Optional[int] = None


@api.post("/bling/variations/fix-existing")
async def bling_fix_existing_variations(payload: FixVariationsRequest) -> dict:
    """Enable cloneInfo=true and situacao=A on ALL existing child variations of a parent.
    Use this to retroactively fix variations that were created before the cloneInfo fix."""
    import bling_variations as bv
    pid = payload.product_id
    if not pid and payload.sku:
        resp = await bling_service.bling_request(
            "GET", "/produtos", params={"codigo": payload.sku, "limite": 5}
        )
        if resp.status_code >= 400:
            raise HTTPException(404, "produto não encontrado")
        items = (resp.json() or {}).get("data") or []
        for it in items:
            if (it.get("codigo") or "").strip().upper() == payload.sku.upper():
                pid = it.get("id")
                break
    if not pid:
        raise HTTPException(400, "Informe product_id OU sku válidos")
    return await bv.fix_existing_variations(pid)


# ---------- Bling Bulk Enrichment ----------
@api.get("/bling/products-with-status")
async def bling_products_with_status(
    pagina: int = 1, limite: int = 50, filtro: str = "all", busca: str = ""
) -> dict:
    """Paginated Bling product list tagged as enriched / not enriched.
    filtro = 'all' | 'enriched' | 'not_enriched'."""
    return await bulk_enrichment.list_products_with_status(pagina, limite, filtro, busca, fast=True)


@api.get("/bling/recent-skus")
async def bling_recent_skus(limit: int = 50) -> dict:
    """Return the last N SKUs registered locally by the JohnDrop bot, joined
    with their current Bling state. Used by the bulk-enrich UI to show a
    quick "últimos N" tab so the user can re-enrich recent products without
    paginating through the whole Bling catalog."""
    return await bulk_enrichment.list_recent_skus(limit=limit)


@api.get("/bling/needs-llm-retry")
async def bling_needs_llm_retry() -> dict:
    """Lista SKUs que foram enriquecidos parcialmente (falha no LLM). Usado
    para reprocessar em lote quando o saldo da Universal Key voltar."""
    from db import db as _db
    skus = []
    async for doc in _db.enrich_pending.find(
        {"needs_llm_retry": True},
        {"_id": 0, "sku": 1, "llm_last_error": 1, "product_id": 1},
    ):
        skus.append(doc)
    return {"total": len(skus), "items": skus}


@api.post("/bling/retry-llm-failed")
async def bling_retry_llm_failed() -> dict:
    """Re-enriquece TODOS os SKUs marcados como needs_llm_retry. Usar quando
    o saldo da Universal Key voltar."""
    from db import db as _db
    ids = []
    async for doc in _db.enrich_pending.find(
        {"needs_llm_retry": True}, {"product_id": 1, "_id": 0}
    ):
        if doc.get("product_id"):
            ids.append(doc["product_id"])
    if not ids:
        return {"ok": True, "message": "Nenhum SKU pendente de retry LLM", "count": 0}
    job = await bulk_enrichment.start(ids)
    # Do not clear the marker before the asynchronous job really succeeds.
    # ``enrich_product_by_sku`` clears it only after both description fields
    # meet the JohnDrop/TrimPro completion contract; a failed retry remains
    # visible in the queue instead of silently looking finished.
    return {"ok": True, "count": len(ids), "job_id": job.get("job_id")}


# ----- Stock Sync (JohnDrop → Bling) ---------------------------------------
_STOCK_SYNC_STATE = {"running": False, "started_at": None, "last_summary": None}


async def _stock_sync_task(*, safe_mode: bool = False) -> None:
    try:
        scrape = await stock_sync_bot.collect_supplier_items()
        items = scrape.get("items") or []
        summary = await stock_sync.run_sync(items, safe_mode=safe_mode)
        summary["catalog_count"] = scrape.get("catalog_count")
        summary["alerts_count"] = scrape.get("alerts_count")
        _STOCK_SYNC_STATE["last_summary"] = summary
    except Exception as e:
        logger.exception("stock_sync task failed: %s", e)
        _STOCK_SYNC_STATE["last_summary"] = {"error": str(e)[:200]}
    finally:
        _STOCK_SYNC_STATE["running"] = False


@api.post("/stock-sync/run")
async def stock_sync_run(safe_mode: bool = Query(True)) -> dict:
    """Trigger a manual stock-sync run (JohnDrop catalog + alerts → Bling).
    Returns immediately; consult /stock-sync/status for progress.
    Safe mode is the default and only plans changes without writing to Bling."""
    if _STOCK_SYNC_STATE["running"]:
        return {"ok": False, "running": True, "message": "Sync já em execução"}
    jd = await johndrop_bot.get_johndrop_credentials()
    if not jd or not jd.get("username"):
        raise HTTPException(400, "Salve o e-mail e a senha da JohnDrop em Configurações")
    st = await bling_service.status()
    if not st.get("connected"):
        raise HTTPException(400, "Conecte o Bling em Configurações antes de sincronizar estoque")
    import asyncio as _aio
    _STOCK_SYNC_STATE["running"] = True
    _STOCK_SYNC_STATE["started_at"] = datetime.now(timezone.utc).isoformat()
    _aio.create_task(_stock_sync_task(safe_mode=safe_mode))
    return {
        "ok": True,
        "running": True,
        "safe_mode": safe_mode,
        "started_at": _STOCK_SYNC_STATE["started_at"],
    }


@api.get("/stock-sync/status")
async def stock_sync_status() -> dict:
    last = await stock_sync.get_last_run()
    return {
        "running": _STOCK_SYNC_STATE["running"],
        "started_at": _STOCK_SYNC_STATE["started_at"],
        "in_memory_summary": _STOCK_SYNC_STATE["last_summary"],
        "last_run": last,
        "schedule": await _get_stock_schedule(),
    }


# Agendamento diário do Sync de Estoque (substitui o cron da Emergent).
# Roda dentro do próprio backend — basta o TotyShop estar ligado no horário.
_STOCK_SCHEDULE_KEY = "stock_sync_schedule"


async def _get_stock_schedule() -> dict:
    doc = await db.settings.find_one({"key": _STOCK_SCHEDULE_KEY}, {"_id": 0})
    val = (doc or {}).get("value") or {}
    return {
        "enabled": bool(val.get("enabled")),
        "time": val.get("time") or "07:00",
        "continuous": bool(val.get("continuous")),
        "interval_minutes": max(5, min(60, int(val.get("interval_minutes") or 10))),
        "safe_mode": bool(val.get("safe_mode", True)),
        "last_auto_run": val.get("last_auto_run"),
        "last_auto_run_at": val.get("last_auto_run_at"),
    }


class StockScheduleRequest(BaseModel):
    enabled: bool
    time: str = "07:00"  # HH:MM, horário de Brasília
    continuous: bool = False
    interval_minutes: int = 10
    safe_mode: bool = True


@api.post("/stock-sync/schedule")
async def stock_sync_schedule(req: StockScheduleRequest) -> dict:
    import re as _re
    if not _re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", req.time or ""):
        raise HTTPException(400, "Horário inválido (use HH:MM)")
    if req.interval_minutes < 5 or req.interval_minutes > 60:
        raise HTTPException(400, "Intervalo inválido (use entre 5 e 60 minutos)")
    cur = await _get_stock_schedule()
    await db.settings.update_one(
        {"key": _STOCK_SCHEDULE_KEY},
        {"$set": {"key": _STOCK_SCHEDULE_KEY, "value": {
            "enabled": req.enabled,
            "time": req.time,
            "continuous": req.continuous,
            "interval_minutes": req.interval_minutes,
            "safe_mode": req.safe_mode,
            "last_auto_run": cur.get("last_auto_run"),
            "last_auto_run_at": cur.get("last_auto_run_at"),
        }}},
        upsert=True,
    )
    return await _get_stock_schedule()


def due_today(now_local: datetime, hhmm: str, last_run_date: Optional[str]) -> bool:
    """True se já passou do horário hoje e ainda não rodou hoje (puro/testável)."""
    h, m = (int(x) for x in hhmm.split(":"))
    today = now_local.date().isoformat()
    return last_run_date != today and (now_local.hour, now_local.minute) >= (h, m)


async def _stock_schedule_loop() -> None:
    import asyncio as _aio
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(os.environ.get("TZ_LOCAL") or "America/Sao_Paulo")
    await _aio.sleep(30)
    while True:
        try:
            sch = await _get_stock_schedule()
            now = datetime.now(tz)
            last_at = sch.get("last_auto_run_at")
            interval_due = True
            if last_at:
                try:
                    last_dt = datetime.fromisoformat(last_at)
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    interval_due = (datetime.now(timezone.utc) - last_dt).total_seconds() >= sch["interval_minutes"] * 60
                except (TypeError, ValueError):
                    interval_due = True
            due = interval_due if sch["continuous"] else due_today(
                now, sch["time"], sch.get("last_auto_run"),
            )
            if sch["enabled"] and not _STOCK_SYNC_STATE["running"] and due:
                jd = await johndrop_bot.get_johndrop_credentials()
                st = await bling_service.status()
                if jd and jd.get("username") and st.get("connected"):
                    await db.settings.update_one(
                        {"key": _STOCK_SCHEDULE_KEY},
                        {"$set": {
                            "value.last_auto_run": now.date().isoformat(),
                            "value.last_auto_run_at": datetime.now(timezone.utc).isoformat(),
                        }},
                    )
                    await robot_service.add_log("info", f"Sync de estoque automático ({sch['time']}) iniciado")
                    _STOCK_SYNC_STATE["running"] = True
                    _STOCK_SYNC_STATE["started_at"] = datetime.now(timezone.utc).isoformat()
                    _aio.create_task(_stock_sync_task(safe_mode=sch["safe_mode"]))
                else:
                    await robot_service.add_log("warning", "Sync automático pulado: JohnDrop ou Bling não conectados")
        except Exception as e:
            logger.warning("stock schedule loop: %s", e)
        await _aio.sleep(60)


# ----- Exportar planilha (JonhDrop "Meus Produtos" → .xlsx) -----------------
class JohnDropExportRequest(BaseModel):
    detailed: bool = True
    max_products: Optional[int] = None


@api.post("/johndrop-export/run")
async def johndrop_export_run(req: Optional[JohnDropExportRequest] = None) -> dict:
    """Inicia a exportação em background. Somente leitura na JonhDrop."""
    req = req or JohnDropExportRequest()
    if johndrop_export.STATE["running"]:
        return {"ok": False, "running": True, "message": "Exportação já em andamento"}
    import asyncio as _aio
    johndrop_export.reset_state(req.detailed)
    _aio.create_task(johndrop_export.run_export(req.detailed, req.max_products))
    return {"ok": True, "running": True, "started_at": johndrop_export.STATE["started_at"]}


@api.post("/johndrop-export/stop")
async def johndrop_export_stop() -> dict:
    """Interrompe e gera a planilha parcial com o que já foi coletado."""
    if not johndrop_export.STATE["running"]:
        return {"ok": False, "message": "Nenhuma exportação em andamento"}
    johndrop_export.STATE["stop_requested"] = True
    return {"ok": True}


@api.get("/johndrop-export/status")
async def johndrop_export_status() -> dict:
    return johndrop_export.get_status()


@api.get("/johndrop-export/download")
async def johndrop_export_download(name: Optional[str] = Query(default=None)):
    path = johndrop_export.resolve_export(name)
    if not path:
        raise HTTPException(status_code=404, detail="Nenhuma planilha encontrada")
    media = (
        "text/csv" if path.suffix.lower() == ".csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return FileResponse(path, media_type=media, filename=path.name)


# ----- Category Mapping (Bling → Marketplaces multiloja) -------------------
_CATMAP_STATE = {"running": False, "started_at": None}


class CatMapRunRequest(BaseModel):
    bling_user: str
    bling_pass: str


async def _catmap_task(bling_user: str, bling_pass: str) -> None:
    try:
        trees = await category_mapping_bot.scan_marketplace_trees(bling_user, bling_pass)
        bling_cats = await category_mapping._get_bling_categories_from_api()
        await category_mapping.generate_suggestions(trees, bling_cats)
    except Exception as e:
        logger.exception("catmap task failed: %s", e)
        await db.category_mapping_runs.update_one(
            {"name": "main"}, {"$set": {"status": "error", "error": str(e)[:300]}},
        )
    finally:
        _CATMAP_STATE["running"] = False


@api.post("/category-mapping/scan")
async def category_mapping_scan(req: CatMapRunRequest) -> dict:
    """Dispara scan das árvores de marketplace + geração de sugestões IA."""
    if _CATMAP_STATE["running"]:
        return {"ok": False, "running": True, "message": "Scan já em execução"}
    import asyncio as _aio
    _CATMAP_STATE["running"] = True
    _CATMAP_STATE["started_at"] = datetime.now(timezone.utc).isoformat()
    _aio.create_task(_catmap_task(req.bling_user, req.bling_pass))
    return {"ok": True, "running": True, "started_at": _CATMAP_STATE["started_at"]}


@api.get("/category-mapping/status")
async def category_mapping_status() -> dict:
    run = await category_mapping.get_run_status()
    return {
        "running": _CATMAP_STATE["running"],
        "started_at": _CATMAP_STATE["started_at"],
        "run": run,
    }


@api.get("/category-mapping/marketplaces")
async def category_mapping_marketplaces() -> dict:
    """Lista marketplaces já escaneados (fonte para o filtro na UI)."""
    items = await category_mapping.list_marketplaces()
    return {"total": len(items), "items": items}


@api.get("/category-mapping/lojas")
async def category_mapping_lojas() -> dict:
    """Lista marketplaces conectados via API Bling (não usa Playwright)."""
    try:
        items = await category_mapping.list_bling_lojas()
        return {"total": len(items), "items": items}
    except Exception as e:
        logger.exception("list_bling_lojas failed: %s", e)
        raise HTTPException(status_code=502, detail=f"Bling API: {e}")


@api.get("/category-mapping/gaps")
async def category_mapping_gaps() -> dict:
    """Categorias Bling sem vínculo em cada loja conectada (via API)."""
    try:
        return await category_mapping.list_gaps()
    except Exception as e:
        logger.exception("list_gaps failed: %s", e)
        raise HTTPException(status_code=502, detail=f"Bling API: {e}")


@api.get("/category-mapping/previews")
async def category_mapping_previews(
    marketplace: Optional[str] = None, limit: int = 500,
) -> dict:
    items = await category_mapping.list_previews(marketplace, limit)
    return {"total": len(items), "items": items}


class ApprovePreviewRequest(BaseModel):
    bling_category_id: int
    marketplace: str
    new_suggestion_id: Optional[str] = None
    approved: bool = True


@api.post("/category-mapping/approve")
async def category_mapping_approve(req: ApprovePreviewRequest) -> dict:
    return await category_mapping.approve_preview(
        req.bling_category_id, req.marketplace,
        req.new_suggestion_id, req.approved,
    )


# ----- Auto-sync novas categorias (P0) --------------------------------------
_AUTOSYNC_STATE = {"running": False, "started_at": None, "last_summary": None}


class CatMapAutoSyncRequest(BaseModel):
    bling_user: str
    bling_pass: str
    apply: bool = True


async def _autosync_task(bling_user: str, bling_pass: str, apply: bool) -> None:
    try:
        summary = await category_mapping.sync_new_categories(
            bling_user, bling_pass, apply=apply,
        )
        _AUTOSYNC_STATE["last_summary"] = summary
    except Exception as e:
        logger.exception("autosync failed: %s", e)
        await db.category_mapping_runs.update_one(
            {"name": "auto_sync"},
            {"$set": {"status": "error", "error": str(e)[:300]}},
        )
    finally:
        _AUTOSYNC_STATE["running"] = False


@api.get("/category-mapping/new-count")
async def category_mapping_new_count() -> dict:
    """Retorna a contagem de categorias Bling sem mapeamento (pendentes)."""
    try:
        n = await category_mapping.count_pending_new()
        return {"pending": n}
    except Exception as e:
        logger.exception("new-count failed: %s", e)
        return {"pending": 0, "error": str(e)[:200]}


@api.post("/category-mapping/sync-new")
async def category_mapping_sync_new(req: CatMapAutoSyncRequest) -> dict:
    """Detecta categorias Bling novas e mapeia+aplica automaticamente."""
    if _AUTOSYNC_STATE["running"]:
        return {"ok": False, "running": True, "message": "Auto-sync já em execução"}
    import asyncio as _aio
    _AUTOSYNC_STATE["running"] = True
    _AUTOSYNC_STATE["started_at"] = datetime.now(timezone.utc).isoformat()
    _aio.create_task(_autosync_task(req.bling_user, req.bling_pass, req.apply))
    return {"ok": True, "running": True, "started_at": _AUTOSYNC_STATE["started_at"]}


@api.get("/category-mapping/sync-new/status")
async def category_mapping_sync_new_status() -> dict:
    run = await category_mapping.get_auto_sync_status()
    return {
        "running": _AUTOSYNC_STATE["running"],
        "started_at": _AUTOSYNC_STATE["started_at"],
        "last_summary": _AUTOSYNC_STATE["last_summary"],
        "run": run,
    }


# ----- API-based sync (não usa Playwright) ----------------------------------
_APISYNC_STATE = {"running": False, "started_at": None, "last_summary": None}


class ApiSyncRequest(BaseModel):
    include_subcategorias: bool = True
    dry_run: bool = False


async def _apisync_task(include_subcategorias: bool, dry_run: bool) -> None:
    try:
        summary = await category_mapping.sync_via_api(
            include_subcategorias=include_subcategorias, dry_run=dry_run,
        )
        _APISYNC_STATE["last_summary"] = summary
    except Exception as e:
        logger.exception("api-sync failed: %s", e)
        await db.category_mapping_runs.update_one(
            {"name": "api_sync"},
            {"$set": {"status": "error", "error": str(e)[:300]}},
        )
    finally:
        _APISYNC_STATE["running"] = False


@api.post("/category-mapping/sync-api")
async def category_mapping_sync_api(req: ApiSyncRequest) -> dict:
    """Sincroniza via API oficial Bling (sem Playwright, sem credenciais web)."""
    if _APISYNC_STATE["running"]:
        return {"ok": False, "running": True, "message": "API-sync já em execução"}
    import asyncio as _aio
    _APISYNC_STATE["running"] = True
    _APISYNC_STATE["started_at"] = datetime.now(timezone.utc).isoformat()
    _aio.create_task(_apisync_task(req.include_subcategorias, req.dry_run))
    return {"ok": True, "running": True, "started_at": _APISYNC_STATE["started_at"]}


@api.get("/category-mapping/sync-api/status")
async def category_mapping_sync_api_status() -> dict:
    run = await category_mapping.get_api_sync_status()
    return {
        "running": _APISYNC_STATE["running"],
        "started_at": _APISYNC_STATE["started_at"],
        "last_summary": _APISYNC_STATE["last_summary"],
        "run": run,
    }


class LojaAliasRequest(BaseModel):
    loja_id: int
    alias: str


@api.put("/category-mapping/lojas/alias")
async def category_mapping_loja_alias(req: LojaAliasRequest) -> dict:
    return await category_mapping.set_loja_alias(req.loja_id, req.alias)


class KnownLojaRequest(BaseModel):
    loja_id: int
    name: str
    sample_code: str = ""


@api.post("/category-mapping/lojas/known")
async def category_mapping_add_known_loja(req: KnownLojaRequest) -> dict:
    """Registra manualmente uma loja Bling (útil para lojas sem vínculos ainda)."""
    return await category_mapping.add_known_loja(req.loja_id, req.name, req.sample_code)


class BulkEnrichRequest(BaseModel):
    product_ids: Optional[list[int]] = None
    skus: Optional[list[str]] = None
    enrich_all_not_enriched: bool = False
    max_items: int = 500


@api.post("/bling/enrich-bulk")
async def bling_enrich_bulk(payload: BulkEnrichRequest) -> dict:
    """Start a background bulk enrichment job.

    Pass product IDs, exact SKUs, or set `enrich_all_not_enriched=true` to scan
    the Bling catalog and queue every non-enriched product.
    """
    ids = payload.product_ids or []
    requested_skus = payload.skus or []
    if len(requested_skus) > 100:
        raise HTTPException(400, "Informe no máximo 100 SKUs por lote")

    sku_report = {"requested": 0, "found": [], "not_found": [], "duplicates": []}
    if requested_skus:
        normalized = []
        seen_skus = set()
        for raw in requested_skus:
            sku = (raw or "").strip()
            if not sku:
                continue
            sku_key = sku.upper()
            if sku_key in seen_skus:
                sku_report["duplicates"].append(sku)
                continue
            seen_skus.add(sku_key)
            normalized.append(sku)
        sku_report["requested"] = len(normalized)
        if not payload.enrich_all_not_enriched and not ids:
            result = await bulk_enrichment.start_by_skus(normalized)
            if not result.get("ok"):
                raise HTTPException(409, result.get("reason", "falha"))
            return {**result, "sku_report": sku_report}
        resolved = await bulk_enrichment.resolve_product_ids_by_skus(normalized)
        sku_report["found"] = resolved["found"]
        sku_report["not_found"] = resolved["not_found"]
        ids.extend(item["id"] for item in resolved["found"])
        ids = list(dict.fromkeys(ids))

    if payload.enrich_all_not_enriched:
        result = await bulk_enrichment.start_all_not_enriched(
            max_items=payload.max_items,
            extra_ids=ids,
        )
        if not result.get("ok"):
            raise HTTPException(409, result.get("reason", "falha"))
        return {**result, "sku_report": sku_report} if requested_skus else result
    if not ids:
        if requested_skus:
            raise HTTPException(404, {"message": "Nenhum SKU encontrado no Bling", "sku_report": sku_report})
        raise HTTPException(400, "Nenhum produto selecionado")
    result = await bulk_enrichment.start(ids)
    if not result.get("ok"):
        raise HTTPException(409, result.get("reason", "falha"))
    return {**result, "sku_report": sku_report} if requested_skus else result


@api.get("/bling/bulk-job")
async def bling_bulk_job_status() -> dict:
    return bulk_enrichment.job.to_dict()


@api.post("/bling/bulk-job/stop")
async def bling_bulk_job_stop() -> dict:
    return await bulk_enrichment.stop()


# ---------- Revisão em lote de produtos (itens 6 e 7) ----------

class ReviewEstimateRequest(BaseModel):
    max_items: Optional[int] = None


@api.post("/review/estimate")
async def review_estimate(payload: ReviewEstimateRequest = None) -> dict:
    """Estimativa de custo de IA ANTES de iniciar a revisão (item 7)."""
    req = payload or ReviewEstimateRequest()
    return await review_service.estimate_cost(req.max_items)


class ReviewStartRequest(BaseModel):
    product_ids: Optional[List[int]] = None
    max_items: int = 200


@api.post("/review/start")
async def review_start(payload: ReviewStartRequest) -> dict:
    if payload.product_ids:
        return await review_service.start(payload.product_ids)
    result = await review_service.start_all_not_enriched(max_items=payload.max_items)
    if not result.get("ok"):
        raise HTTPException(409, result.get("reason", "falha"))
    return result


@api.get("/review/status")
async def review_status() -> dict:
    return review_service.status()


@api.post("/review/pause")
async def review_pause() -> dict:
    return await review_service.pause()


@api.post("/review/resume")
async def review_resume() -> dict:
    return await review_service.resume()


@api.post("/review/stop")
async def review_stop() -> dict:
    return await review_service.stop()


@api.post("/review/mark-delete")
async def review_mark_delete(payload: dict) -> dict:
    """Marca um produto para exclusão (item 6 — só exclui após aprovação)."""
    return await review_service.mark_for_delete(
        int(payload.get("product_id", 0)), payload.get("sku", ""),
        payload.get("name", ""), payload.get("reason", "estrutura de variação incorreta"),
    )


@api.post("/review/approve-deletes")
async def review_approve_deletes() -> dict:
    """Usuário aprova as exclusões pendentes (item 6)."""
    return await review_service.approve_deletions()


@api.post("/review/clear-delete-list")
async def review_clear_delete_list() -> dict:
    return await review_service.clear_delete_list()


@api.delete("/bling/products/{product_id}")
async def bling_delete_product(product_id: int) -> dict:
    """Exclui um produto no Bling (item 6 — só após aprovação na revisão)."""
    resp = await bling_service.bling_request("DELETE", f"/produtos/{product_id}")
    if resp.status_code >= 400:
        raise HTTPException(resp.status_code, resp.text[:500])
    return {"ok": True, "product_id": product_id}


# ---------- Limpeza de imagens duplicadas / triplicadas no Bling ----------

class ImageScanRequest(BaseModel):
    scope: str = "variations"  # "variations" | "all"
    sku_filter: str = ""
    max_products: int = 200
    include_redundant_children: bool = False


class SurgicalCleanupRequest(BaseModel):
    bling_user: str
    bling_pass: str
    scan_id: Optional[str] = None
    product_ids: Optional[List[int]] = None
    dry_run: bool = True
    max_deletes: int = 500


class PeriodCleanupRequest(BaseModel):
    bling_user: str
    bling_pass: str
    start_date: str
    end_date: str
    scan_id: Optional[str] = None
    dry_run: bool = True
    max_pages: int = 20
    max_deletes: int = 1000


@api.post("/bling/image-cleaner/scan")
async def bling_image_cleaner_scan(req: ImageScanRequest) -> dict:
    """Inicia análise somente leitura de imagens duplicadas/triplicadas via API v3 do Bling."""
    state = bling_image_cleaner.get_scan_state()
    if state.get("running"):
        return {"ok": False, "running": True, "message": "Análise já em execução"}
    import asyncio as _aio
    _aio.create_task(bling_image_cleaner.run_duplicate_scan(
        scope=req.scope,
        sku_filter=req.sku_filter,
        max_products=req.max_products,
        include_redundant_children=req.include_redundant_children,
    ))
    return {"ok": True, "running": True}


@api.post("/bling/image-cleaner/scan/stop")
async def bling_image_cleaner_scan_stop() -> dict:
    return bling_image_cleaner.request_stop_scan()


@api.get("/bling/image-cleaner/status")
async def bling_image_cleaner_status() -> dict:
    latest = await bling_image_cleaner.get_latest_scan_summary()
    try:
        bling_st = await bling_service.status()
    except Exception:
        bling_st = {"connected": False}
    return {
        "scan": bling_image_cleaner.get_scan_state(),
        "cleanup": bling_files_bot.get_cleanup_state(),
        "export": bling_image_export.get_export_state(),
        "latest_scan": latest,
        "bling_api_connected": bool(bling_st.get("connected")),
    }


class BlingWebLoginTestRequest(BaseModel):
    bling_user: str
    bling_pass: str


@api.post("/bling/image-cleaner/test-login")
async def bling_image_cleaner_test_login(req: BlingWebLoginTestRequest) -> dict:
    """Testa login web no Gerenciador de arquivos do Bling em modo somente leitura."""
    return await bling_files_bot.test_bling_web_login(req.bling_user, req.bling_pass)


class BrowserCleanupScriptRequest(BaseModel):
    scan_id: Optional[str] = None
    product_ids: Optional[List[int]] = None
    max_deletes: int = 5000
    mode: str = "duplicates"  # "duplicates" | "structure"


@api.post("/bling/image-cleaner/browser-script")
async def bling_image_cleaner_browser_script(req: BrowserCleanupScriptRequest) -> dict:
    """Gera comando pronto para rodar na aba já logada do Gerenciador de arquivos do Bling (sem senha/2FA)."""
    return await bling_image_cleaner.generate_browser_cleanup_script(
        scan_id=req.scan_id,
        product_ids=req.product_ids,
        max_deletes=req.max_deletes,
        mode=req.mode,
    )


@api.get("/bling/image-cleaner/export/status")
async def bling_image_cleaner_export_status() -> dict:
    """Status of the automatic parent/simple image archive."""
    return bling_image_export.get_export_state()


@api.get("/bling/image-maintenance/status")
async def bling_image_maintenance_status() -> dict:
    """Status of automatic per-product image archiving."""
    return {
        "worker": image_maintenance.get_state(),
        "recent": await image_maintenance.list_recent(50),
    }


@api.get("/bling/image-cleaner/export/download")
async def bling_image_cleaner_export_download():
    """Download the latest automatic image archive."""
    path = bling_image_export.latest_export_path()
    if not path:
        raise HTTPException(404, "A exportação ainda não foi concluída")
    return FileResponse(path, media_type="application/zip", filename=path.name)


@api.get("/bling/image-maintenance/download/{file_name}")
async def bling_image_maintenance_download(file_name: str):
    """Download one per-product archive for the local image-bank agent."""
    safe_name = Path(file_name).name
    path = bling_image_export.exports_dir() / safe_name
    if not path.exists() or not safe_name.endswith(".zip"):
        raise HTTPException(404, "Arquivo de imagem não encontrado")
    return FileResponse(path, media_type="application/zip", filename=safe_name)


@api.get("/bling/image-cleaner/results")
async def bling_image_cleaner_results(
    scan_id: Optional[str] = None,
    search: str = "",
    only_missing_photos: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    return await bling_image_cleaner.list_scan_results(
        scan_id=scan_id, search=search, only_missing_photos=only_missing_photos, limit=limit, offset=offset,
    )


@api.post("/bling/image-cleaner/cleanup/surgical")
async def bling_image_cleaner_cleanup_surgical(req: SurgicalCleanupRequest) -> dict:
    """Remove no Gerenciador de Arquivos do Bling apenas as duplicatas confirmadas."""
    if not req.bling_user.strip() or not req.bling_pass.strip():
        raise HTTPException(400, "Informe usuário e senha web do Bling")
    if bling_files_bot.get_cleanup_state().get("running"):
        return {"ok": False, "running": True, "message": "Limpeza já em execução"}
    scan = await bling_image_cleaner.get_latest_scan_full(req.scan_id)
    if not scan:
        raise HTTPException(400, "Execute primeiro a Análise de Duplicatas (Etapa 1)")
    import asyncio as _aio
    _aio.create_task(bling_files_bot.run_surgical_cleanup(
        bling_user=req.bling_user.strip(),
        bling_pass=req.bling_pass,
        scan_id=req.scan_id,
        product_ids=req.product_ids,
        dry_run=req.dry_run,
        max_deletes=req.max_deletes,
    ))
    return {"ok": True, "running": True, "dry_run": req.dry_run}


@api.post("/bling/image-cleaner/cleanup/period")
async def bling_image_cleaner_cleanup_period(req: PeriodCleanupRequest) -> dict:
    """Remove arquivos duplicados ou órfãos por período no Gerenciador de Arquivos (exige análise completa)."""
    if not req.bling_user.strip() or not req.bling_pass.strip():
        raise HTTPException(400, "Informe usuário e senha web do Bling")
    if bling_files_bot.get_cleanup_state().get("running"):
        return {"ok": False, "running": True, "message": "Limpeza já em execução"}
    try:
        bling_files_bot._validate_br_date(req.start_date)
        bling_files_bot._validate_br_date(req.end_date)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    scan = await bling_image_cleaner.get_latest_scan_full(req.scan_id)
    if not scan or not scan.get("complete") or scan.get("scope") != "all":
        raise HTTPException(
            400,
            "Escudo Anti-Perda: execute primeiro uma Análise de 'Catálogo Completo' (sem limite) "
            "antes de usar a limpeza por período.",
        )
    import asyncio as _aio
    _aio.create_task(bling_files_bot.run_period_cleanup(
        bling_user=req.bling_user.strip(),
        bling_pass=req.bling_pass,
        start_date=req.start_date.strip(),
        end_date=req.end_date.strip(),
        scan_id=req.scan_id,
        dry_run=req.dry_run,
        max_pages=req.max_pages,
        max_deletes=req.max_deletes,
    ))
    return {"ok": True, "running": True, "dry_run": req.dry_run}


@api.post("/bling/image-cleaner/cleanup/stop")
async def bling_image_cleaner_cleanup_stop() -> dict:
    return bling_files_bot.request_stop_cleanup()


# ---------- Dashboard ----------
@api.get("/dashboard/stats", response_model=DashboardStats)
async def dashboard_stats() -> DashboardStats:
    pricing_count = await db.pricing.count_documents({})
    bling = await bling_service.status()
    jd = await johndrop_bot.get_johndrop_credentials()
    shopee_creds = await shopee_bot.get_shopee_credentials_status()
    # Dashboard metrics continue to represent JohnDrop; TrimPro owns a
    # separate execution screen and log stream.
    processed = await robot_service.count_logs_today(bot="johndrop")
    success = await robot_service.count_logs_today("success", bot="johndrop")
    failed = await robot_service.count_logs_today("error", bot="johndrop")
    return DashboardStats(
        pricing_rows=pricing_count,
        bling_connected=bling.get("connected", False),
        johndrop_configured=bool(jd),
        products_processed_today=processed,
        success_today=success,
        failed_today=failed,
        robot_state=robot_service.robot.state,
        shopee_configured=shopee_creds.get("configured", False),
        shopee_state=shopee_bot.shopee_robot.state,
    )


api.include_router(social_router)
api.include_router(social_ad_router)
api.include_router(social_scheduler_router)
api.include_router(pinterest_router)
api.include_router(social_onboarding_router)
api.include_router(youtube_router)
api.include_router(enrichment_tracker_router)
api.include_router(enrich_worker_router)
api.include_router(image_proxy_router)
api.include_router(diag_router)
admin_service.setup(app, api)
app.include_router(api)

def _csv_env(name: str) -> list[str]:
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


_ALLOW_IFRAME_EMBED = os.environ.get("ALLOW_IFRAME_EMBED", "").strip().lower() in {"1", "true", "yes"}
_CORS_ORIGINS = _csv_env("CORS_ORIGINS")


class _SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        # CSP is the supported way to control embedding. Local/Arena preview
        # can opt in explicitly; the internet-facing default prevents
        # clickjacking of the robot-control panel.
        response.headers["Content-Security-Policy"] = (
            "frame-ancestors *" if _ALLOW_IFRAME_EMBED else "frame-ancestors 'self'"
        )
        if "x-frame-options" in response.headers:
            del response.headers["x-frame-options"]
        return response


app.add_middleware(_SecurityHeaders)
app.add_middleware(
    CORSMiddleware,
    allow_credentials=False,
    allow_origins=_CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

try:
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")
except Exception:
    pass

FRONTEND_BUILD = Path(os.environ.get("FRONTEND_BUILD") or (PROJECT_ROOT / "frontend" / "build"))
_STATIC_DIR = FRONTEND_BUILD / "static"
if _STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="frontend-static")


def _index_html() -> FileResponse:
    index = FRONTEND_BUILD / "index.html"
    if not index.exists():
        raise HTTPException(404, "frontend não compilado")
    return FileResponse(
        index,
        media_type="text/html; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "frame-ancestors *",
            "X-Frame-Options": "ALLOWALL",
        },
    )


@app.get("/conectar-bling/{ticket}")
async def conectar_bling_launch(request: Request, ticket: str, dl: int = 0):
    """Landing page for OAuth. Auto-redirects only outside the Arena iframe.
    ``dl=1`` sends the page as a file so Chrome's download bar can open it."""
    rec = _OAUTH_TICKETS.get(ticket)
    copy_url = str(request.base_url).rstrip("/") + f"/conectar-bling/{ticket}"
    origin = request.headers.get("x-forwarded-proto")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if origin and host:
        copy_url = f"{origin.split(',')[0].strip()}://{host.split(',')[0].strip()}/conectar-bling/{ticket}"
    headers = {}
    if dl:
        headers["Content-Disposition"] = 'attachment; filename="conectar-bling.html"'
    if not rec:
        return HTMLResponse(
            _conectar_bling_html("", copy_url, expired=True),
            status_code=404,
            headers=headers,
        )
    created = rec.get("created_at")
    if created and datetime.now(timezone.utc) - created > _OAUTH_TICKET_TTL:
        _OAUTH_TICKETS.pop(ticket, None)
        return HTMLResponse(
            _conectar_bling_html("", copy_url, expired=True),
            status_code=410,
            headers=headers,
        )
    return HTMLResponse(_conectar_bling_html(rec["url"], copy_url), headers=headers)


@app.get("/")
async def spa_root():
    return _index_html()


@app.get("/{full_path:path}")
async def spa_fallback(full_path: str):
    """Serve the React build so the app runs on a single public URL (no Emergent)."""
    if full_path.startswith("api/"):
        raise HTTPException(404, "Not Found")
    if not FRONTEND_BUILD.exists():
        raise HTTPException(404, "frontend não compilado")
    candidate = (FRONTEND_BUILD / full_path).resolve()
    build_root = FRONTEND_BUILD.resolve()
    if str(candidate).startswith(str(build_root)) and candidate.is_file():
        return FileResponse(candidate)
    return _index_html()
