"""Central de atividade: avisos (notificações), visão "acontecendo agora" e agendamento do Sync de Estoque."""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import bulk_enrichment
import johndrop_products
import stock_sync
from db import db
from robot_service import add_log

logger = logging.getLogger(__name__)
router = APIRouter(tags=["activity"])

SCHEDULE_KEY = "stock_sync_schedule"
DEFAULT_TZ = "America/Sao_Paulo"
_SCHED_STATE: dict = {"task": None, "last_check": None}
STOCK_STATE: dict = {}  # apontado pelo server para _STOCK_SYNC_STATE (running/started_at)


class SchedulePayload(BaseModel):
    enabled: bool
    time: str = "06:00"
    tz: str = DEFAULT_TZ


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def notify(kind: str, level: str, title: str, message: str, **details) -> None:
    doc = {
        "id": str(uuid.uuid4()),
        "type": kind,
        "level": level,
        "title": title,
        "message": message,
        "details": details,
        "read": False,
        "created_at": _now_iso(),
    }
    await db.notifications.insert_one(doc)


async def get_schedule() -> dict:
    doc = await db.settings.find_one({"key": SCHEDULE_KEY}, {"_id": 0})
    val = (doc or {}).get("value") or {}
    sched = {
        "enabled": bool(val.get("enabled")),
        "time": val.get("time") or "06:00",
        "tz": val.get("tz") or DEFAULT_TZ,
        "last_auto_run_date": val.get("last_auto_run_date"),
        "last_auto_run_at": val.get("last_auto_run_at"),
    }
    sched["next_run_at"] = _next_run(sched) if sched["enabled"] else None
    return sched


def _next_run(sched: dict) -> Optional[str]:
    try:
        tz = ZoneInfo(sched.get("tz") or DEFAULT_TZ)
        hh, mm = [int(x) for x in (sched.get("time") or "06:00").split(":")]
    except Exception:
        return None
    now = datetime.now(tz)
    candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    already_ran_today = sched.get("last_auto_run_date") == now.date().isoformat()
    if candidate <= now or already_ran_today:
        candidate = candidate + timedelta(days=1)
    return candidate.isoformat()


async def _scheduler_loop(trigger: Callable[[], Awaitable[dict]]) -> None:
    while True:
        try:
            sched = await get_schedule()
            _SCHED_STATE["last_check"] = _now_iso()
            if sched["enabled"]:
                tz = ZoneInfo(sched["tz"])
                now = datetime.now(tz)
                today = now.date().isoformat()
                if now.strftime("%H:%M") == sched["time"] and sched.get("last_auto_run_date") != today:
                    await db.settings.update_one(
                        {"key": SCHEDULE_KEY},
                        {"$set": {"value.last_auto_run_date": today, "value.last_auto_run_at": _now_iso()}},
                    )
                    res = await trigger()
                    await add_log("info", f"Sync de Estoque agendado ({sched['time']}) iniciado automaticamente: {res}")
                    await notify("stock_sync_scheduled", "info", "Sync de Estoque automático iniciado",
                                 f"Horário agendado {sched['time']} ({sched['tz']}).")
        except Exception as e:
            logger.warning("stock sync scheduler: %s", e)
        await asyncio.sleep(30)


def start_stock_sync_scheduler(trigger: Callable[[], Awaitable[dict]]) -> None:
    if _SCHED_STATE.get("task") and not _SCHED_STATE["task"].done():
        return
    _SCHED_STATE["task"] = asyncio.create_task(_scheduler_loop(trigger))


@router.get("/stock-sync/schedule")
async def read_schedule() -> dict:
    return await get_schedule()


@router.put("/stock-sync/schedule")
async def write_schedule(payload: SchedulePayload) -> dict:
    try:
        hh, mm = [int(x) for x in payload.time.split(":")]
        assert 0 <= hh < 24 and 0 <= mm < 60
        ZoneInfo(payload.tz)
    except Exception as exc:
        raise HTTPException(400, "Horário ou fuso inválido (use HH:MM)") from exc
    time_str = f"{hh:02d}:{mm:02d}"
    await db.settings.update_one(
        {"key": SCHEDULE_KEY},
        {"$set": {"key": SCHEDULE_KEY, "value.enabled": payload.enabled, "value.time": time_str, "value.tz": payload.tz}},
        upsert=True,
    )
    await add_log("info", f"Agendamento do Sync de Estoque: {'ativado' if payload.enabled else 'desativado'} às {time_str} ({payload.tz})")
    return await get_schedule()


@router.get("/activity/overview")
async def activity_overview() -> dict:
    job = bulk_enrichment.job.to_dict()
    job.pop("items", None)
    job["missing_ids_count"] = len(bulk_enrichment.job.missing_ids)
    job["missing_ids"] = bulk_enrichment.job.missing_ids[:50]

    last_sync = await stock_sync.get_last_run() or {}
    last_sync.pop("reports", None)
    sync_running = bool(STOCK_STATE.get("running"))
    if last_sync.get("status") == "running" and not sync_running:
        last_sync["status"] = "interrupted"

    worker = {
        "pending": await db.enrich_pending.count_documents({"status": "pending"}),
        "processing": await db.enrich_pending.count_documents({"status": "processing"}),
        "done": await db.enrich_pending.count_documents({"status": "done"}),
        "giveup": await db.enrich_pending.count_documents({"status": "giveup"}),
    }
    try:
        from enrich_worker import _WORKER_STATE
        worker["running"] = bool(_WORKER_STATE.get("running"))
        worker["last_tick"] = _WORKER_STATE.get("last_tick")
    except Exception:
        worker["running"] = False
    processing = await db.enrich_pending.find({"status": "processing"}, {"_id": 0, "sku": 1}).limit(3).to_list(3)
    worker["current_skus"] = [p.get("sku") for p in processing]

    notifications = await db.notifications.find({"read": False}, {"_id": 0}).sort("created_at", -1).limit(20).to_list(20)
    logs = await db.robot_logs.find({}, {"_id": 0}).sort("created_at", -1).limit(12).to_list(12)

    return {
        "bulk_job": job,
        "stock_sync": {"running": sync_running, "started_at": STOCK_STATE.get("started_at"),
                       "last_run": last_sync, "schedule": await get_schedule()},
        "worker": worker,
        "johndrop_ids": await johndrop_products.status(),
        "notifications": notifications,
        "recent_logs": logs,
        "generated_at": _now_iso(),
    }


@router.get("/activity/notifications")
async def list_notifications(limit: int = 50, unread_only: bool = False) -> dict:
    q = {"read": False} if unread_only else {}
    items = await db.notifications.find(q, {"_id": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    return {"items": items, "unread": await db.notifications.count_documents({"read": False})}


@router.post("/activity/notifications/{notification_id}/read")
async def mark_read(notification_id: str) -> dict:
    r = await db.notifications.update_one({"id": notification_id}, {"$set": {"read": True}})
    return {"ok": r.matched_count > 0}


@router.post("/activity/notifications/read-all")
async def mark_all_read() -> dict:
    r = await db.notifications.update_many({"read": False}, {"$set": {"read": True}})
    return {"ok": True, "updated": r.modified_count}
