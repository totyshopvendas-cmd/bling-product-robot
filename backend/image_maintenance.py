"""Automatic post-enrichment image maintenance queue.

The queue is intentionally read-only against Bling: it fetches the completed
product, exports only the parent/simple gallery, and records structural cleanup
targets. Actual attachment deletion remains a separate authenticated cleanup
operation because Bling v3 does not expose a reliable attachment-delete API.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

import bling_service
import bling_image_cleaner
import bling_image_export
from db import db

logger = logging.getLogger(__name__)
_QUEUE: Optional[asyncio.Queue] = None
_WORKER_TASK = None
_STATE = {"running": False, "queued": 0, "processed": 0, "failed": 0, "last_sku": None, "last_error": None}


def get_state() -> dict:
    return dict(_STATE)


async def enqueue_product(product_id: int, sku: str) -> dict:
    """Idempotently queue a product whose enrichment and stock are complete."""
    pid = int(product_id)
    sku = (sku or "").strip()
    existing = await db.image_maintenance_queue.find_one(
        {"product_id": pid, "status": {"$in": ["queued", "processing", "done"]}},
        {"_id": 0, "status": 1, "file_name": 1},
        sort=[("created_at", -1)],
    )
    if existing:
        return {"ok": True, "duplicate": True, **existing}
    doc = {
        "product_id": pid,
        "sku": sku,
        "status": "queued",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "file_name": None,
        "error": None,
    }
    await db.image_maintenance_queue.insert_one(doc)
    _STATE["queued"] += 1
    if _QUEUE is not None:
        await _QUEUE.put({"product_id": pid, "sku": sku})
    return {"ok": True, "queued": True, "product_id": pid, "sku": sku}


async def _process(item: dict) -> None:
    pid = int(item["product_id"])
    sku = item.get("sku") or str(pid)
    await db.image_maintenance_queue.update_one(
        {"product_id": pid, "status": "queued"},
        {"$set": {"status": "processing", "started_at": datetime.now(timezone.utc).isoformat()}},
    )
    try:
        response = await bling_service.bling_request("GET", f"/produtos/{pid}")
        response.raise_for_status()
        product = (response.json() or {}).get("data") or {}
        if not product:
            raise RuntimeError("Produto completo não retornado pelo Bling")
        fmt = (product.get("formato") or "S").upper()
        images = bling_image_cleaner._extract_internal_images(product)
        record = {
            "product_id": product.get("id") or pid,
            "sku": (product.get("codigo") or sku).strip(),
            "nome": (product.get("nome") or "").strip(),
            "formato": fmt,
            "images": images,
        }
        export_id = f"product_{pid}_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        export_result = await bling_image_export.build_image_export([record], export_id=export_id)
        if not export_result.get("ok"):
            raise RuntimeError(export_result.get("error") or "Falha ao exportar imagens")
        await db.image_maintenance_queue.update_one(
            {"product_id": pid, "status": "processing"},
            {"$set": {
                "status": "done",
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "file_name": export_result.get("file_name"),
                "images_found": len(images),
                "images_downloaded": bling_image_export.get_export_state().get("images_downloaded", 0),
                "cleanup_ready": bool(fmt == "V" and any(c.get("midia") for c in product.get("variacoes") or [])),
            }},
        )
        _STATE["processed"] += 1
        _STATE["last_sku"] = record["sku"]
    except Exception as exc:
        logger.exception("image maintenance failed for %s", sku)
        await db.image_maintenance_queue.update_one(
            {"product_id": pid, "status": "processing"},
            {"$set": {"status": "error", "error": str(exc)[:300], "finished_at": datetime.now(timezone.utc).isoformat()}},
        )
        _STATE["failed"] += 1
        _STATE["last_error"] = str(exc)[:300]


async def _worker() -> None:
    _STATE["running"] = True
    while True:
        item = await _QUEUE.get()
        try:
            await _process(item)
        finally:
            _STATE["queued"] = max(0, _STATE["queued"] - 1)
            _QUEUE.task_done()


def start_worker() -> None:
    global _QUEUE, _WORKER_TASK
    if _WORKER_TASK and not _WORKER_TASK.done():
        return
    _QUEUE = asyncio.Queue()
    _WORKER_TASK = asyncio.create_task(_worker())
    asyncio.create_task(_restore_pending())


async def _restore_pending() -> None:
    """Requeue products that were waiting when the process restarted."""
    try:
        rows = await db.image_maintenance_queue.find(
            {"status": {"$in": ["queued", "processing"]}},
            {"_id": 0, "product_id": 1, "sku": 1},
        ).to_list(500)
        for row in rows:
            await db.image_maintenance_queue.update_one(
                {"product_id": row["product_id"]},
                {"$set": {"status": "queued", "error": None}},
            )
            await _QUEUE.put(row)
            _STATE["queued"] += 1
    except Exception:
        logger.exception("could not restore image maintenance queue")


async def list_recent(limit: int = 50) -> list:
    rows = await db.image_maintenance_queue.find({}, {"_id": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    return rows
