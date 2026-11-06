"""Resumable, bounded export queue. Only GET requests are made to Bling."""
import asyncio
import uuid
from datetime import datetime, timezone
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from db import db
import bling_multistore
import magalu_export as exporter
from export_profiles import PLATFORMS, validate_rows, snapshot_workbook, table_workbook

router = APIRouter(prefix="/product-exports", tags=["product-exports"])
tasks = {}


class ExportRequest(BaseModel):
    destinations: list[str] = Field(default_factory=list, max_length=500)
    all_stores: bool = False
    skus: list[str] = Field(default_factory=list, max_length=20)
    source: Literal["all", "johndrop", "dropper"] = "all"
    in_stock_only: bool = False
    limit: int = Field(default=5, ge=1, le=20)


def now():
    return datetime.now(timezone.utc).isoformat()


async def initialize_exports():
    await db.product_export_jobs.create_index("id", unique=True)
    await db.product_export_jobs.create_index("active", unique=True, partialFilterExpression={"active": True})
    await db.product_export_snapshots.create_index([("job_id", 1), ("sku", 1)], unique=True)
    await db.product_export_jobs.update_many({"active": True}, {"$set": {
        "active": False, "status": "paused", "message": "Interrompido por reinício; pronto para retomar.", "updated_at": now()}})


@router.get("/destinations")
async def destinations() -> dict:
    stores, warning = [], None
    try:
        channels = await bling_multistore._get_json("/canais-venda", {})
        for channel in channels:
            if channel.get("id"):
                kind = str(channel.get("tipo") or "").lower()
                platform = kind if kind in {"shopee", "amazon", "kwai"} else "generic"
                stores.append({"id": f"store-{channel['id']}", "store_id": channel["id"],
                               "name": channel.get("descricao") or channel.get("nome") or f"{channel.get('tipo', 'Loja')} {channel['id']}",
                               "platform": platform, "format": "Planilha para revisão · sem publicação automática"})
    except Exception:
        warning = "Lojas Bling indisponíveis nesta consulta. As plataformas de planilha continuam disponíveis."
    return {"platforms": PLATFORMS, "stores": stores, "warning": warning, "publication_supported": False,
            "publication_note": "Arquivo não publica produtos. Vínculo multiloja não equivale a publicação; suporte de anúncios depende da integração específica."}


async def _job(job_id: str) -> dict:
    job = await db.product_export_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(404, "Exportação não encontrada")
    return job


async def _run(job_id: str):
    try:
        job = await _job(job_id)
        for position, sku in enumerate(job["skus"], 1):
            current = await _job(job_id)
            if current["status"] != "running":
                await db.product_export_jobs.update_one({"id": job_id}, {"$set": {"status": "paused", "active": False, "updated_at": now()}})
                return
            saved = await db.product_export_snapshots.find_one({"job_id": job_id, "sku": sku}, {"_id": 0, "status": 1})
            if saved and saved["status"] != "error":
                continue
            await db.product_export_jobs.update_one({"id": job_id}, {"$set": {"current": sku, "updated_at": now()}})
            source, rows, checks, error = "bling", [], [], None
            try:
                product = await exporter._find_full_by_sku(sku)
                if not product:
                    product = await exporter._fallback_product_from_raw(sku)
                    source = "cache"
                if not product:
                    raise ValueError("SKU não encontrado no Bling nem no cache.")
                if job["in_stock_only"] and source != "bling":
                    raise ValueError("Filtro de estoque requer consulta atual ao Bling; cache não confirma saldo.")
                group = await exporter._build_parent_rows(product, position, False, True)
                rows = group["rows"]
                stock_warnings = []
                if job["in_stock_only"]:
                    stock_warnings = [{"sku": r["SKU"], "field": "Estoque", "reason": "Linha excluída: estoque não confirmado no Bling"}
                                      for r in rows if r.get("STOCK_CONFIRMED") is not True]
                    rows = [r for r in rows if r.get("STOCK_CONFIRMED") is True and (r.get("ESTOQUE") or 0) > 0]
                for dest in job["destinations"]:
                    issues = validate_rows(rows, dest["platform"], source) if rows else []
                    issues += stock_warnings
                    issues += [{"field": "Conferência da origem", "reason": warning} for warning in group.get("warnings", [])]
                    checks.append({"destination": dest["id"], "name": dest["name"], "issues": issues})
            except Exception as exc:
                error = str(exc)[:200]
            await db.product_export_snapshots.update_one({"job_id": job_id, "sku": sku}, {"$set": {
                "position": position, "rows": rows, "source": source, "checks": checks, "error": error,
                "status": "error" if error else "review" if rows else "filtered", "updated_at": now()}}, upsert=True)
        errors = await db.product_export_snapshots.count_documents({"job_id": job_id, "status": "error"})
        await db.product_export_jobs.update_one({"id": job_id}, {"$set": {
            "active": False, "status": "error" if errors else "completed", "current": None,
            "message": "Há itens com falha; retome para tentar novamente." if errors else "Arquivos preparados para revisão. Nada foi publicado.", "updated_at": now()}})
    except Exception:
        await db.product_export_jobs.update_one({"id": job_id}, {"$set": {
            "status": "error", "active": False, "message": "Fila interrompida. Os itens concluídos foram preservados.", "updated_at": now()}})
    finally:
        tasks.pop(job_id, None)


def _launch(job_id: str):
    tasks[job_id] = asyncio.create_task(_run(job_id))


@router.post("/jobs")
async def create_job(req: ExportRequest) -> dict:
    available = {d["id"]: d for d in PLATFORMS}
    wanted = list(dict.fromkeys(req.destinations))
    if req.all_stores or any(d.startswith("store-") for d in wanted):
        choices = await destinations()
        if choices["warning"]:
            raise HTTPException(409, "Conecte o Bling para selecionar lojas reais; nenhuma loja foi presumida.")
        available.update({d["id"]: d for d in choices["stores"]})
        if req.all_stores:
            wanted = list(dict.fromkeys(wanted + [d["id"] for d in choices["stores"]]))
    if not wanted or any(d not in available for d in wanted):
        raise HTTPException(422, "Selecione pelo menos um destino válido.")
    skus = list(dict.fromkeys(s.strip() for s in req.skus if s.strip()))
    if not skus:
        if req.source == "all":
            skus = await exporter._recent_skus(req.limit)
        else:
            query = {"source": "dropper"} if req.source == "dropper" else {"source": {"$ne": "dropper"}}
            docs = await db.product_raw.find(query, {"_id": 0, "sku": 1}).sort("updated_at", -1).limit(req.limit).to_list(req.limit)
            skus = list(dict.fromkeys(d["sku"] for d in docs if d.get("sku")))
    elif req.source != "all":
        docs = await db.product_raw.find({"sku": {"$in": skus}}, {"_id": 0, "sku": 1, "source": 1}).to_list(100)
        matches = {d["sku"] for d in docs if (d.get("source") == "dropper") == (req.source == "dropper")}
        skus = [s for s in skus if s in matches]
    skus = skus[:req.limit]
    if not skus:
        raise HTTPException(422, "Nenhum SKU encontrado para os filtros selecionados.")
    job = {"id": str(uuid.uuid4()), "active": True, "status": "running", "skus": skus,
           "destinations": [available[d] for d in wanted], "in_stock_only": req.in_stock_only,
           "source_filter": req.source, "created_at": now(), "updated_at": now(), "publication": "not_requested"}
    try:
        await db.product_export_jobs.insert_one(dict(job))
    except DuplicateKeyError:
        raise HTTPException(409, "Já existe uma fila de exportação em execução.")
    _launch(job["id"])
    return job


@router.get("/jobs")
async def list_jobs() -> list[dict]:
    return await db.product_export_jobs.find({}, {"_id": 0}).sort("created_at", -1).limit(10).to_list(10)


@router.get("/jobs/{job_id}")
async def job_status(job_id: str) -> dict:
    job = await _job(job_id)
    snapshots = await db.product_export_snapshots.find({"job_id": job_id}, {"_id": 0, "rows": 0}).sort("position", 1).to_list(20)
    return {**job, "items": snapshots, "processed": len(snapshots), "total": len(job["skus"])}


@router.post("/jobs/{job_id}/stop")
async def stop_job(job_id: str) -> dict:
    await _job(job_id)
    await db.product_export_jobs.update_one({"id": job_id, "status": "running"}, {"$set": {"status": "pausing", "updated_at": now()}})
    return await job_status(job_id)


@router.post("/jobs/{job_id}/resume")
async def resume_job(job_id: str) -> dict:
    await _job(job_id)
    try:
        updated = await db.product_export_jobs.update_one({"id": job_id, "status": {"$in": ["paused", "error"]}},
                                                         {"$set": {"active": True, "status": "running", "message": None, "updated_at": now()}})
    except DuplicateKeyError:
        raise HTTPException(409, "Já existe outra exportação em execução.")
    if not updated.modified_count:
        raise HTTPException(409, "Esta fila não está pausada nem com falha.")
    _launch(job_id)
    return await job_status(job_id)


@router.get("/jobs/{job_id}/files/{destination_id}")
async def download(job_id: str, destination_id: str):
    job = await _job(job_id)
    snapshots = await db.product_export_snapshots.find({"job_id": job_id}, {"_id": 0}).sort("position", 1).to_list(20)
    if job["status"] in {"running", "pausing"}:
        raise HTTPException(409, "Pare ou aguarde a fila antes de baixar o retrato dos dados.")
    if destination_id == "pending":
        records = []
        for item in snapshots:
            if item.get("error"):
                records.append([item["sku"], "Todos", "Consulta", item["error"]])
            for check in item.get("checks", []):
                for issue in check["issues"]:
                    records.append([issue.get("sku", item["sku"]), check["name"], issue["field"], issue["reason"]])
        content, extension = table_workbook(["SKU", "Destino", "Campo", "Pendência"], records, "Pendencias"), "xlsx"
    else:
        destination = next((d for d in job["destinations"] if d["id"] == destination_id), None)
        if not destination:
            raise HTTPException(404, "Destino não pertence a esta exportação.")
        rows = [row for item in snapshots if item["status"] != "error" for row in item.get("rows", [])]
        if not rows:
            raise HTTPException(409, "Nenhuma linha disponível com os filtros escolhidos.")
        content, extension = snapshot_workbook(destination["platform"], rows)
    filename = f"{destination_id}_revisar_{job_id[:8]}.{extension}"
    return StreamingResponse(BytesIO(content), media_type="application/octet-stream",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})