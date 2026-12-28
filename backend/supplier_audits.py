"""Persistent, read-only supplier reports. All provider actions are GET/browser reads."""
import asyncio
import csv
import io
import uuid
from collections import Counter
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from db import db
from audit_bling_reads import now, ReadError
import stock_audit
import image_audit

router = APIRouter(prefix="/supplier-audits", tags=["supplier-audits"])
Kind = Literal["stock", "images"]
tasks = {}


class AuditRequest(BaseModel):
    skus: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("skus")
    @classmethod
    def clean_skus(cls, values):
        values = [v.strip() for v in values if v.strip()]
        if any(len(v) > 100 or any(ord(c) < 32 for c in v) for v in values):
            raise ValueError("SKU inválido")
        return list(dict.fromkeys(values))


class RunResponse(BaseModel):
    run: dict | None


async def execute(kind, run_id, skus):
    counts = Counter()

    async def progress(message):
        await db.supplier_audit_runs.update_one({"id": run_id}, {"$set": {"progress": message}})

    async def save_item(item):
        doc = {**item, "id": str(uuid.uuid4()), "run_id": run_id}
        await db.supplier_audit_items.insert_one(doc)
        counts[item["state"]] += 1
        await db.supplier_audit_runs.update_one({"id": run_id}, {"$set": {"counts": dict(counts), "total": sum(counts.values())}})

    try:
        metadata = await stock_audit.run_report(progress, save_item) if kind == "stock" else await image_audit.run_report(skus, progress, save_item)
        await db.supplier_audit_runs.update_one({"id": run_id}, {"$set": {**metadata, "status": "done", "finished_at": now(), "progress": "Conferência finalizada"}})
    except Exception as exc:
        message = str(exc) if isinstance(exc, ReadError) else "Conferência interrompida; resultados parciais não confirmam o catálogo completo."
        await db.supplier_audit_runs.update_one({"id": run_id}, {"$set": {"status": "error", "complete": False, "error": message, "finished_at": now()}})
    finally:
        tasks.pop(kind, None)


@router.post("/{kind}/runs", response_model=RunResponse, status_code=202)
async def start(kind: Kind, request: AuditRequest):
    if kind in tasks:
        raise HTTPException(409, "Já existe uma conferência deste tipo em andamento.")
    run = {"id": str(uuid.uuid4()), "kind": kind, "status": "running", "started_at": now(),
           "progress": "Iniciando consulta somente leitura", "counts": {}, "total": 0, "complete": False}
    # Reserve before any await so concurrent POSTs cannot schedule two jobs.
    tasks[kind] = None
    try:
        await db.supplier_audit_runs.insert_one(dict(run))
        tasks[kind] = asyncio.create_task(execute(kind, run["id"], request.skus))
    except Exception:
        tasks.pop(kind, None)
        raise
    return {"run": run}


@router.get("/{kind}/latest", response_model=RunResponse)
async def latest(kind: Kind):
    run = await db.supplier_audit_runs.find_one({"kind": kind}, {"_id": 0}, sort=[("started_at", -1)])
    if run and run["status"] == "running" and kind not in tasks:
        run = {**run, "status": "interrupted", "complete": False, "error": "Consulta interrompida pela reinicialização; inicie uma nova conferência."}
    return {"run": run}


async def checked_run(run_id):
    run = await db.supplier_audit_runs.find_one({"id": run_id}, {"_id": 0})
    if not run:
        raise HTTPException(404, "Relatório não encontrado.")
    return run


@router.get("/runs/{run_id}/items")
async def items(run_id: str, state: str = "all", q: str = "", offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    await checked_run(run_id)
    query = {"run_id": run_id}
    if state != "all":
        query["state"] = state
    if q.strip():
        import re
        query["sku"] = {"$regex": re.escape(q.strip()[:100]), "$options": "i"}
    rows = await db.supplier_audit_items.find(query, {"_id": 0}).sort("sku", 1).skip(offset).limit(limit).to_list(limit)
    return {"items": rows, "total": await db.supplier_audit_items.count_documents(query)}


def csv_cell(value):
    text = "" if value is None else str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text


@router.get("/runs/{run_id}/csv")
async def download(run_id: str):
    run = await checked_run(run_id)
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(["SKU", "Situação", "JohnDrop", "Leitura JohnDrop", "Leitura Bling", "ID Bling", "Tipo", "Físico", "Virtual", "Fotos repetidas", "Observação"])
    async for item in db.supplier_audit_items.find({"run_id": run_id}, {"_id": 0}).sort("sku", 1):
        for balance in item.get("balances") or [{}]:
            values = [item["sku"], item["state"], item.get("supplier_stock"), item.get("supplier_observed_at"), item.get("bling_observed_at"),
                      balance.get("product_id", item.get("product_id")), balance.get("kind"), balance.get("physical"), balance.get("virtual"), item.get("duplicate_count"), item.get("reason")]
            writer.writerow([csv_cell(v) for v in values])
    return Response("\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="conferencia-{run["kind"]}-{run_id}.csv"'})