"""FastAPI server for TotyShop Automation."""
import math
import os
from typing import Optional
import logging
from pathlib import Path
from datetime import datetime, timezone

from fastapi import FastAPI, APIRouter, UploadFile, File, HTTPException, Body, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
from pydantic import BaseModel

ROOT_DIR = Path(__file__).parent
PROJECT_ROOT = ROOT_DIR.parent
# A raiz .env tem prioridade (compatível com a prévia original); backend/.env
# completa valores ausentes. Uso local normal: tudo em backend/.env.
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv(ROOT_DIR / ".env", override=False)

# Chromium/Playwright fica dentro da pasta do projeto no uso local (Windows).
_pw_path = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
if not _pw_path:
    _pw_path = str(PROJECT_ROOT / "tools" / "ms-playwright")
elif not os.path.isabs(_pw_path):
    _pw_path = str((PROJECT_ROOT / _pw_path).resolve())
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _pw_path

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
from chromium_runtime import queue_installation
from llm_cleaner import llm_clean_title
import bling_enrichment
import bulk_enrichment
import johndrop_products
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
import activity_center
import category_mapping
import category_mapping_bot
from shopee_guard import router as shopee_router
from magalu_export import router as magalu_router
from supplier_audits import router as supplier_audits_router
from bling_audit import router as bling_audit_router
from variation_detector import router as variation_detector_router
from export_audit import router as export_audit_router
from product_exports import router as product_exports_router, initialize_exports
import admin_service


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
logger = logging.getLogger(__name__)


app = FastAPI(title="TotyShop Automation")
api = APIRouter(prefix="/api")


@app.on_event("shutdown")
async def _shutdown() -> None:
    try:
        from db import stop_local_persistence
        stop_local_persistence()
    except Exception as e:
        logger.warning(f"banco local (shutdown): {e}")
    # Processos filhos do Playwright podem travar o encerramento e impedir o
    # reload/restart de subir o novo servidor. Garante saída em até 5s.
    import threading
    threading.Timer(5.0, lambda: os._exit(0)).start()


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
        await initialize_exports()
    except Exception as e:
        logger.warning(f"exports init: {e}")
    try:
        await init_indexes()
    except Exception as e:
        logger.warning(f"index init: {e}")
    try:
        pricing_count = pricing_service.count()
        if pricing_count:
            logger.info("Tabela de preços carregada: %s linhas", pricing_count)
        else:
            logger.warning("Tabela de preços vazia/ausente — importe o CSV/XLSX em Tabela de Preços")
    except Exception as e:
        logger.warning(f"tabela de preços: {e}")
    # Auto-install Chromium if missing (container may be reset between deploys).
    # Uses dynamic version detection — works with any playwright version.
    try:
        if not johndrop_bot.chromium_status()["installed"]:
            if os.environ.get("TOTYSHOP_DISABLE_CHROMIUM_AUTOINSTALL", "").strip().lower() in ("1", "true", "yes", "sim"):
                logger.info("Chromium ausente — auto-instalação desativada por ambiente")
            else:
                logger.warning("Chromium ausente — instalando em background...")
                queue_installation(johndrop_bot._ensure_chromium_installed)
        else:
            logger.info(f"Chromium pronto: {johndrop_bot._find_chromium_binary()}")
    except Exception as e:
        logger.warning(f"chromium auto-install skipped: {e}")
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
    # Retoma lote interrompido por reinício do servidor
    try:
        resumed = await bulk_enrichment.resume_interrupted()
        if resumed:
            logger.warning(f"Bulk job resumed: {resumed.get('id')} {resumed.get('completed')}/{resumed.get('total')}")
    except Exception as e:
        logger.warning(f"bulk job resume failed: {e}")
    # Agendador diário do Sync de Estoque
    try:
        activity_center.STOCK_STATE = _STOCK_SYNC_STATE
        activity_center.start_stock_sync_scheduler(_start_stock_sync)
        logger.info("Stock sync scheduler started")
    except Exception as e:
        logger.warning(f"stock sync scheduler failed: {e}")


@api.get("/")
async def root() -> dict:
    return {"app": "TotyShop Automation", "version": "0.1"}


@app.get("/healthz", include_in_schema=False)
async def healthz() -> JSONResponse:
    return JSONResponse(
        {"status": "ok", "service": "totyshop", "time": datetime.now(timezone.utc).isoformat()},
        headers={"Cache-Control": "no-store"},
    )


@api.get("/system/chromium-status")
async def system_chromium_status() -> dict:
    """Returns whether Playwright Chromium is installed & ready. Used by the UI
    to disable the 'Iniciar Robô (REAL)' button when the browser isn't ready."""
    return johndrop_bot.chromium_status()


@api.post("/system/install-chromium")
async def system_install_chromium() -> dict:
    """Trigger a background Chromium install. Idempotent — returns immediately."""
    status = johndrop_bot.chromium_status()
    if status["installed"]:
        return {"ok": True, "already_installed": True, "path": status["path"]}
    queue_installation(johndrop_bot._ensure_chromium_installed)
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
    try:
        content = await file.read()
    except Exception as e:
        return {"imported": 0, "errors": [f"Falha ao ler o arquivo: {e}"]}
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(413, "Arquivo muito grande (>50MB)")
    name = (file.filename or "").lower()
    if name.endswith(".xls"):
        return {"imported": 0, "errors": ["Arquivo .xls antigo não é suportado. Salve como .xlsx ou .csv e importe de novo."]}
    try:
        res = await pricing_service.import_csv(content)
    except Exception as e:
        logger.exception("pricing upload failed: %s", e)
        return {"imported": 0, "errors": [f"Falha ao importar a tabela: {e}"]}
    return res


@api.get("/pricing/lookup", response_model=PriceLookupResponse)
async def lookup_price_endpoint(cost: float = Query(...)) -> PriceLookupResponse:
    if not math.isfinite(cost) or cost < 0:
        raise HTTPException(400, "Informe um custo válido (número maior ou igual a zero)")
    return await pricing_service.lookup_price(cost)


@api.get("/pricing/stats")
async def pricing_stats() -> dict:
    return await pricing_service.stats()


@api.get("/pricing/export")
async def pricing_export():
    """Exporta a tabela de preços atual (importada via CSV) como download CSV."""
    from fastapi.responses import StreamingResponse

    async def gen():
        yield "Custo do Catálogo;Preço da Loja;Preço de Venda\n"
        for cost_cents, store_price, sale_price in pricing_service.export_rows():
            cost = f"{cost_cents / 100:.2f}".replace(".", ",")
            yield f"{cost};{store_price};{sale_price}\n"

    return StreamingResponse(
        gen(), media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=tabela_precos.csv"},
    )


# ---------- Bling OAuth ----------
def _public_base(request: Request, origin: Optional[str] = None) -> str:
    if origin and origin.strip():
        return origin.strip().rstrip("/")
    env = (os.environ.get("APP_BASE_URL") or "").strip().rstrip("/")
    if env:
        return env
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    host = host.split(",")[0].strip()
    return f"{proto}://{host}".rstrip("/") if host else "http://127.0.0.1:8000"


@api.get("/bling/authorize-url")
async def bling_authorize_url(request: Request, next: str = "/configuracoes", origin: str | None = None) -> dict:
    return {"url": await bling_service.build_authorize_url(next, _public_base(request, origin))}


@api.get("/bling/oauth-config")
async def bling_oauth_config(request: Request, origin: str | None = None) -> dict:
    return await bling_service.oauth_config(_public_base(request, origin))


@api.get("/bling/callback")
async def bling_callback(
    code: str | None = None, state: str | None = None, error: str | None = None
) -> RedirectResponse:
    app_base = (os.environ.get("APP_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")
    if error:
        return RedirectResponse(f"{app_base}/configuracoes?bling_error={error}")
    if not code or not state:
        return RedirectResponse(f"{app_base}/configuracoes?bling_error=missing_code")
    try:
        state_data = bling_service.parse_state(state)
        tokens = await bling_service.exchange_code(code)
        await bling_service.save_tokens(tokens)
        next_path = state_data.get("next", "/configuracoes")
        return RedirectResponse(f"{app_base}{next_path}?bling=connected")
    except HTTPException as he:
        return RedirectResponse(f"{app_base}/configuracoes?bling_error={he.detail}")
    except Exception as e:
        return RedirectResponse(f"{app_base}/configuracoes?bling_error={str(e)[:100]}")


@api.get("/bling/status")
async def bling_status() -> dict:
    return await bling_service.status()


@api.get("/bling/credentials-check")
async def bling_credentials_check() -> dict:
    return await bling_service.check_client_credentials()


@api.get("/bling/ping")
async def bling_ping() -> dict:
    return await bling_service.ping()


class BlingAppCreds(BaseModel):
    client_id: str
    client_secret: str = ""


@api.post("/settings/bling-app")
async def set_bling_app_creds(creds: BlingAppCreds) -> dict:
    return await bling_service.save_bling_app_creds(creds.client_id, creds.client_secret)


@api.post("/bling/disconnect")
async def bling_disconnect_ep() -> dict:
    await bling_service.disconnect()
    return {"ok": True}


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


# ---------- Robot ----------
@api.post("/robot/start", response_model=RobotStatusResponse)
async def robot_start(cfg: RobotJobConfig = Body(default_factory=RobotJobConfig)) -> RobotStatusResponse:
    if robot_service.robot.state == "running":
        raise HTTPException(400, "Robô já está em execução")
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
async def robot_logs(limit: int = 100) -> list:
    return await robot_service.get_logs(limit)


@api.post("/robot/logs/clear")
async def robot_logs_clear() -> dict:
    await robot_service.clear_logs()
    return {"ok": True}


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
    return await bling_enrichment.enrich_product_by_sku(
        payload.sku, payload.raw_title, payload.raw_description,
        johndrop_id=payload.johndrop_id, cost=payload.cost, images=payload.images,
        allow_variations=True,
    )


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
    return await bulk_enrichment.list_products_with_status(pagina, limite, filtro, busca)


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
    # Limpa a flag depois (o job fica em background — flag será revalidada
    # naturalmente ao próximo enrichment se falhar de novo)
    await _db.enrich_pending.update_many(
        {"needs_llm_retry": True},
        {"$unset": {"needs_llm_retry": "", "llm_last_error": ""}},
    )
    return {"ok": True, "count": len(ids), "job_id": job.get("job_id")}


# ----- Stock Sync (JohnDrop → Bling) ---------------------------------------
_STOCK_SYNC_STATE = {"running": False, "started_at": None, "last_summary": None}


async def _stock_sync_task() -> None:
    import uuid as _uuid
    run_id = str(_uuid.uuid4())
    try:
        await stock_sync.start_run(run_id)
        scrape = await stock_sync_bot.collect_supplier_items(
            on_phase=lambda phase: stock_sync.set_phase(run_id, phase),
        )
        items = scrape.get("items") or []
        await stock_sync.set_phase(run_id, "aplicando_bling", catalog_count=scrape.get("catalog_count"), alerts_count=scrape.get("alerts_count"))
        summary = await stock_sync.run_sync(items, run_id=run_id)
        summary["catalog_count"] = scrape.get("catalog_count")
        summary["alerts_count"] = scrape.get("alerts_count")
        _STOCK_SYNC_STATE["last_summary"] = summary
        await activity_center.notify(
            "stock_sync_done", "success", "Sync de Estoque concluído",
            f"{summary.get('total', 0)} SKUs verificados · {summary.get('stock_updates', 0)} estoque alterado · "
            f"{summary.get('price_updates', 0)} preço alterado · {summary.get('unchanged', 0)} já iguais · "
            f"{summary.get('not_found', 0)} sem cadastro no Bling",
            run_id=run_id, **{k: summary.get(k) for k in ("total", "stock_updates", "price_updates", "unchanged", "not_found", "errors")},
        )
    except Exception as e:
        logger.exception("stock_sync task failed: %s", e)
        _STOCK_SYNC_STATE["last_summary"] = {"error": str(e)[:200]}
        await stock_sync.fail_run(run_id, str(e)[:200])
        await activity_center.notify("stock_sync_error", "error", "Sync de Estoque falhou", str(e)[:200], run_id=run_id)
    finally:
        _STOCK_SYNC_STATE["running"] = False


async def _start_stock_sync() -> dict:
    if _STOCK_SYNC_STATE["running"]:
        return {"ok": False, "running": True, "message": "Sync já em execução"}
    import asyncio as _aio
    _STOCK_SYNC_STATE["running"] = True
    _STOCK_SYNC_STATE["started_at"] = datetime.now(timezone.utc).isoformat()
    _aio.create_task(_stock_sync_task())
    return {"ok": True, "running": True, "started_at": _STOCK_SYNC_STATE["started_at"]}


@api.post("/stock-sync/run")
async def stock_sync_run() -> dict:
    """Trigger a manual stock-sync run (JohnDrop catalog + alerts → Bling).
    Returns immediately; consult /stock-sync/status for progress."""
    return await _start_stock_sync()


@api.get("/stock-sync/status")
async def stock_sync_status() -> dict:
    last = await stock_sync.get_last_run()
    if last and last.get("status") == "running" and not _STOCK_SYNC_STATE["running"]:
        last = {**last, "status": "interrupted"}
    return {
        "running": _STOCK_SYNC_STATE["running"],
        "started_at": _STOCK_SYNC_STATE["started_at"],
        "in_memory_summary": _STOCK_SYNC_STATE["last_summary"],
        "last_run": last,
    }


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
    enrich_all_not_enriched: bool = False
    all_products: bool = False
    mode: str = "full"  # full | supplier_stores
    max_items: int = 500
    order: str = "asc"  # asc = antigo→novo | desc = novo→antigo


@api.post("/bling/enrich-bulk")
async def bling_enrich_bulk(payload: BulkEnrichRequest) -> dict:
    """Start a background bulk job.

    mode="full": enriquecimento completo (IA só quando falta conteúdo + variações + fornecedor + multiloja).
    mode="supplier_stores": só fornecedor JONH + multiloja (sem IA) — ideal para
    preencher produtos antigos. `all_products=true` varre todo o catálogo ativo.
    """
    if payload.mode not in ("full", "supplier_stores"):
        raise HTTPException(400, "mode inválido")
    if payload.order not in ("asc", "desc"):
        raise HTTPException(400, "order inválido")
    ids = payload.product_ids or []
    if payload.enrich_all_not_enriched:
        result = await bulk_enrichment.start_query("not_enriched", payload.max_items, mode=payload.mode, order=payload.order)
        if not result.get("ok"):
            raise HTTPException(409, result.get("reason", "falha"))
        return result
    if payload.all_products:
        result = await bulk_enrichment.start_query("all_products", payload.max_items, mode=payload.mode, order=payload.order)
        if not result.get("ok"):
            raise HTTPException(409, result.get("reason", "falha"))
        return result
    if not ids:
        raise HTTPException(400, "Nenhum produto selecionado")
    result = await bulk_enrichment.start(ids, mode=payload.mode, order=payload.order)
    if not result.get("ok"):
        raise HTTPException(409, result.get("reason", "falha"))
    return result


# ---------- JohnDrop "Meus Produtos" IDs + Multiloja ----------
@api.get("/johndrop/products/status")
async def johndrop_products_status() -> dict:
    return await johndrop_products.status()


@api.post("/johndrop/products/refresh")
async def johndrop_products_refresh() -> dict:
    """Varre 'Meus Produtos' na JohnDrop em background e atualiza o cache SKU → Id."""
    import asyncio as _aio
    st = await johndrop_products.status()
    if st.get("running"):
        return {"ok": True, "started": False, **st}
    _aio.create_task(johndrop_products.refresh())
    return {"ok": True, "started": True, **st}


@api.get("/johndrop/products/lookup")
async def johndrop_products_lookup(sku: str = Query(...)) -> dict:
    return {"sku": sku, "johndrop_id": await johndrop_products.get_johndrop_id(sku)}


class MultistoreApplyRequest(BaseModel):
    product_id: int
    johndrop_id: Optional[str] = None


@api.post("/bling/multistore/apply")
async def bling_multistore_apply(payload: MultistoreApplyRequest) -> dict:
    """Aplica fornecedor JONH + multiloja em um único produto (sem IA)."""
    full = await bling_enrichment._fetch_bling_product_full(payload.product_id)
    if not full:
        raise HTTPException(404, "Produto não encontrado no Bling")
    sku = (full.get("codigo") or "").strip()
    if not sku:
        raise HTTPException(400, "Produto sem SKU")
    return await bling_enrichment.apply_supplier_and_stores(
        payload.product_id, sku, full, payload.johndrop_id, None,
    )


@api.get("/bling/multistore/status/{product_id}")
async def bling_multistore_status(product_id: int) -> dict:
    """Estado atual no Bling: fornecedor JONH e vínculos nas lojas alvo."""
    import bling_multistore
    return await bling_multistore.get_product_status(product_id)


@api.get("/bling/bulk-job")
async def bling_bulk_job_status() -> dict:
    return bulk_enrichment.job.to_dict()


@api.post("/bling/bulk-job/stop")
async def bling_bulk_job_stop() -> dict:
    return await bulk_enrichment.stop()


# ---------- Dashboard ----------
@api.get("/dashboard/stats", response_model=DashboardStats)
async def dashboard_stats() -> DashboardStats:
    pricing_count = pricing_service.count()
    bling = await bling_service.status()
    jd = await johndrop_bot.get_johndrop_credentials()
    processed = await robot_service.count_logs_today()
    success = await robot_service.count_logs_today("success")
    failed = await robot_service.count_logs_today("error")
    return DashboardStats(
        pricing_rows=pricing_count,
        bling_connected=bling.get("connected", False),
        johndrop_configured=bool(jd),
        products_processed_today=processed,
        success_today=success,
        failed_today=failed,
        robot_state=robot_service.robot.state,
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
api.include_router(shopee_router)
api.include_router(activity_center.router)
api.include_router(magalu_router)
api.include_router(supplier_audits_router)
api.include_router(bling_audit_router)
api.include_router(variation_detector_router)
api.include_router(export_audit_router)
api.include_router(product_exports_router)
# Recursos de app próprio: login opcional (APP_PASSWORD), chaves de IA e backup.
admin_service.setup(app, api)
app.include_router(api)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=False,
    allow_origins=[o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- Frontend React buildado servido pelo próprio FastAPI ----------
FRONTEND_BUILD = Path(os.environ.get("FRONTEND_BUILD") or (PROJECT_ROOT / "frontend" / "build"))
_STATIC_DIR = FRONTEND_BUILD / "static"
if _STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="frontend-static")


def _index_html() -> FileResponse:
    index = FRONTEND_BUILD / "index.html"
    if not index.exists():
        raise HTTPException(404, "frontend não compilado — rode INICIAR_TOTYSHOP.bat novamente")
    return FileResponse(
        index,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
async def spa_root():
    return _index_html()


@app.get("/{full_path:path}")
async def spa_fallback(full_path: str):
    """Serve o build do React para o painel funcionar em um único endereço local."""
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(404, "Not Found")
    if not FRONTEND_BUILD.exists():
        raise HTTPException(404, "frontend não compilado")
    build_root = FRONTEND_BUILD.resolve()
    candidate = (FRONTEND_BUILD / full_path).resolve()
    try:
        inside = candidate.is_relative_to(build_root)
    except AttributeError:  # Python < 3.9 (não é o caso do pacote, mas mantém compatível)
        inside = str(candidate).startswith(str(build_root) + os.sep)
    if inside and candidate.is_file():
        return FileResponse(candidate)
    return _index_html()
