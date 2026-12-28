"""Bulk Bling enrichment service.

Lets the user select Bling products (or all not-yet-enriched) and re-runs
the LLM enrichment pipeline (short description + 8 bullets + category) on each.

Job state is kept in-memory: only one bulk job runs at a time.
"""
import asyncio
import uuid
from datetime import datetime, timezone
from typing import Optional, List

import bling_service
import bling_enrichment
from db import db
from robot_service import add_log


# ---------------------------------------------------------------- helpers

def _has_content(product: dict) -> bool:
    """Descrição curta + complementar já preenchidas → não gastar IA de novo."""
    return bool((product.get("descricaoCurta") or "").strip()) and bool((product.get("descricaoComplementar") or "").strip())


def _is_core_enriched(product: dict) -> bool:
    """Campos centrais do projeto já aplicados no produto."""
    short = (product.get("descricaoCurta") or "").strip()
    comp = (product.get("descricaoComplementar") or "").strip()
    brand = (product.get("marca") or "").strip().lower()
    return (
        bool(short)
        and bool(comp)
        and brand in ("generico", "generica")
        and int(product.get("condicao") or 0) == 1
        and str(product.get("tipoProducao") or "").strip().upper() == "T"
        and (product.get("gtin") or "") == ""
        and (product.get("gtinEmbalagem") or "") == ""
    )


async def _fetch_full(product_id: int) -> Optional[dict]:
    try:
        resp = await bling_service.bling_request("GET", f"/produtos/{product_id}")
    except Exception:
        return None
    if resp.status_code >= 400:
        return None
    body = resp.json()
    return body.get("data")


async def _collect_top_level_overviews(busca: str = "", max_items: int = 5000, order: str = "asc") -> List[dict]:
    """Lista pais/simples do Bling ordenados por ID (asc = antigo→novo, desc = novo→antigo)."""
    items: List[dict] = []
    pagina = 1
    while pagina < 100 and len(items) < max_items:
        params = {"pagina": pagina, "limite": 100, "criterio": 2}
        if busca:
            params["pesquisa"] = busca
        try:
            resp = await bling_service.bling_request("GET", "/produtos", params=params)
        except Exception:
            break
        if resp.status_code >= 400:
            break
        page_items = (resp.json() or {}).get("data") or []
        for it in page_items:
            if it.get("id") and not it.get("idProdutoPai"):
                items.append(it)
                if len(items) >= max_items:
                    break
        if len(page_items) < 100:
            break
        pagina += 1
    items.sort(key=lambda it: int(it.get("id") or 0), reverse=(order == "desc"))
    return items[:max_items]


async def _inspect_product_completion(product: dict) -> dict:
    """Estado real do projeto para um produto pai/simples."""
    import bling_multistore
    import johndrop_products

    product_id = product.get("id")
    sku = (product.get("codigo") or "").strip()
    johndrop_id = await johndrop_products.get_johndrop_id(sku) if sku else None
    multistore_status = await bling_multistore.get_product_status(product_id) if product_id else {}
    core_enriched = _is_core_enriched(product)
    multistore_complete = bling_multistore.is_status_complete(multistore_status, johndrop_id)

    reasons: list[str] = []
    if not core_enriched:
        reasons.append("conteúdo")
    if not johndrop_id:
        reasons.append("id_johndrop")
    if not multistore_complete:
        reasons.append("fornecedor_multiloja")

    return {
        "id": product_id,
        "codigo": sku,
        "nome": product.get("nome") or "",
        "preco": product.get("preco") or 0,
        "situacao": product.get("situacao") or "",
        "marca": product.get("marca") or "",
        "categoria_id": (product.get("categoria") or {}).get("id"),
        "enriched": core_enriched and multistore_complete and bool(johndrop_id),
        "core_enriched": core_enriched,
        "johndrop_id": johndrop_id,
        "supplier_complete": bool((multistore_status.get("supplier") or {}).get("linked")),
        "stores_complete": multistore_complete,
        "pending_reason": ", ".join(reasons) if reasons else "",
    }


async def list_products_with_status(
    pagina: int = 1, limite: int = 50, filtro: str = "all", busca: str = ""
) -> dict:
    """Lista produtos do mais antigo para o mais novo e considera o projeto completo.

    'not_enriched' aqui significa faltar qualquer etapa do projeto: conteúdo,
    ID JohnDrop, fornecedor ou multiloja.
    """
    limite = min(max(limite, 1), 100)
    overviews = await _collect_top_level_overviews(busca=busca)
    if not overviews and busca:
        return {"items": [], "pagina": pagina, "limite": limite, "filtro": filtro, "has_more": False}
    if not overviews:
        return {
            "items": [],
            "pagina": pagina,
            "limite": limite,
            "filtro": filtro,
            "has_more": False,
            "error": "Bling temporariamente indisponível para listar produtos",
        }

    start = max(0, (pagina - 1) * limite)
    matched: List[dict] = []
    inspected = 0
    for ov in overviews:
        pid = ov.get("id")
        full = await _fetch_full(pid) if pid else None
        if not full:
            continue
        item = await _inspect_product_completion(full)
        include = (
            filtro == "all"
            or (filtro == "enriched" and item["enriched"])
            or (filtro == "not_enriched" and not item["enriched"])
        )
        if include:
            matched.append(item)
        inspected += 1
        if len(matched) >= start + limite + 1:
            break

    has_more = len(matched) > start + limite
    page_items = matched[start:start + limite]
    if not has_more and inspected < len(overviews):
        # ainda havia itens a inspecionar, logo existe próxima página potencial
        has_more = True
    return {
        "items": page_items,
        "pagina": pagina,
        "limite": limite,
        "filtro": filtro,
        "has_more": has_more,
    }


# ---------------------------------------------------------------- job state

class BulkJob:
    def __init__(self) -> None:
        self.id: Optional[str] = None
        self.state: str = "idle"  # idle | running | stopped | done | error
        self.mode: str = "full"
        self.order: str = "asc"
        self.resumed: bool = False
        self.phase: str = "idle"  # idle | collecting | processing
        self.note: Optional[str] = None
        self.total: int = 0
        self.completed: int = 0
        self.success: int = 0
        self.errors: int = 0
        self.skipped: int = 0
        self.current_sku: Optional[str] = None
        self.current_name: Optional[str] = None
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        self.items: List[dict] = []  # per-product result log
        self.missing_ids: List[str] = []  # SKUs que ficaram sem ID JohnDrop
        self._stop = False
        self._task: Optional[asyncio.Task] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "mode": self.mode,
            "order": self.order,
            "resumed": self.resumed,
            "phase": self.phase,
            "note": self.note,
            "total": self.total,
            "completed": self.completed,
            "success": self.success,
            "errors": self.errors,
            "skipped": self.skipped,
            "current_sku": self.current_sku,
            "current_name": self.current_name,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "items": self.items[-200:],  # cap returned list
            "missing_ids_count": len(self.missing_ids),
        }


job = BulkJob()


async def _persist(**fields) -> None:
    """Espelha o estado do job no Mongo para retomar após reinício do servidor."""
    if not job.id:
        return
    try:
        await db.bulk_jobs.update_one(
            {"job_id": job.id},
            {"$set": {"job_id": job.id, "updated_at": datetime.now(timezone.utc).isoformat(), **fields}},
            upsert=True,
        )
    except Exception:
        pass


async def _persist_progress() -> None:
    await _persist(
        state=job.state, phase=job.phase, completed=job.completed, success=job.success,
        errors=job.errors, skipped=job.skipped, total=job.total, items=job.items[-500:],
        missing_ids=job.missing_ids[-500:],
        current_sku=job.current_sku, note=job.note, finished_at=job.finished_at,
    )


async def _notify_finished(label: str) -> None:
    try:
        import activity_center
        n_missing = len(job.missing_ids)
        level = "success" if job.state == "done" and job.errors == 0 else "warning"
        title = f"{label} em lote {'concluído' if job.state == 'done' else job.state}"
        message = f"{job.success} ok, {job.errors} erro(s), {job.completed}/{job.total} processados"
        if n_missing:
            message += f" · {n_missing} produto(s) ficaram SEM ID JohnDrop"
        await activity_center.notify(
            "bulk_done", level, title, message,
            job_id=job.id, mode=job.mode, order=job.order, success=job.success, errors=job.errors,
            total=job.total, missing_ids=job.missing_ids[:200], missing_ids_count=n_missing,
        )
    except Exception:
        pass


# ---------------------------------------------------------------- runners

async def _enrich_one(product_id: int, mode: str = "full") -> dict:
    """Fetch a single product from Bling, then run the standard enrichment flow.
    mode="supplier_stores" pula a IA e aplica só fornecedor + multiloja."""
    full = await _fetch_full(product_id)
    if not full:
        return {"ok": False, "reason": "produto não encontrado no Bling"}
    sku = (full.get("codigo") or "").strip()
    name = (full.get("nome") or "").strip()
    raw_desc = (full.get("descricao") or "").strip()
    if not sku:
        return {"ok": False, "reason": "produto sem SKU"}
    if mode == "supplier_stores":
        res = await bling_enrichment.apply_supplier_and_stores(product_id, sku, full, None, None)
        if not res.get("ok"):
            res["reason"] = res.get("supplier") if str(res.get("supplier", "")).startswith("error") else \
                "; ".join(f"{k}: {v}" for k, v in (res.get("stores") or {}).items() if str(v).startswith("error"))
        return res
    if _has_content(full):
        return await bling_enrichment.complete_existing_product(product_id, sku, full)
    return await bling_enrichment.enrich_product_by_sku(sku, name, raw_desc, allow_variations=True)


def _result_message(result: dict) -> str:
    stores = result.get("stores") or {}
    parts = []
    if result.get("variations_created"):
        parts.append(f"{result['variations_created']} variações")
    if result.get("supplier"):
        parts.append(f"fornecedor={result['supplier']}")
    if stores:
        parts.append("lojas: " + ", ".join(f"{k}={v}" for k, v in stores.items()))
    if not result.get("johndrop_id"):
        parts.append("sem ID JohnDrop")
    prefix = "completado sem IA · " if result.get("skipped_llm") else ("enriquecido · " if "variations_detected" in result else "")
    return prefix + (" · ".join(parts) or "ok")


def _reset_job(mode: str, order: str = "asc") -> None:
    job.state = "running"
    job.mode = mode
    job.order = order
    job.resumed = False
    job.phase = "processing"
    job.note = None
    job.total = 0
    job.completed = 0
    job.success = 0
    job.errors = 0
    job.skipped = 0
    job.items = []
    job.missing_ids = []
    job.started_at = datetime.now(timezone.utc).isoformat()
    job.finished_at = None
    job.current_sku = None
    job.current_name = None


async def _process_job_items(product_ids: List[int], mode: str, label: str, start_index: int = 0) -> None:
    job.phase = "processing"
    job.total = len(product_ids)
    await _persist(product_ids=product_ids, total=job.total, phase="processing")
    if start_index:
        await add_log("info", f"{label} em lote retomado: {start_index}/{job.total} já feitos")
    else:
        await add_log("info", f"{label} em lote iniciado: {job.total} produtos")
    for pid in product_ids[start_index:]:
        if job._stop:
            job.state = "stopped"
            await add_log("warning", f"{label} em lote interrompido pelo usuário")
            break
        preview = await _fetch_full(pid) or {}
        job.current_sku = (preview.get("codigo") or "").strip() or str(pid)
        job.current_name = (preview.get("nome") or "").strip()[:80]

        try:
            result = await _enrich_one(pid, mode)
            if result.get("ok") and not result.get("johndrop_id") and job.current_sku not in job.missing_ids:
                job.missing_ids.append(job.current_sku)
            if result.get("ok"):
                job.success += 1
                job.items.append({
                    "product_id": pid,
                    "sku": job.current_sku,
                    "name": job.current_name,
                    "status": "success",
                    "message": _result_message(result),
                })
            else:
                job.errors += 1
                job.items.append({
                    "product_id": pid,
                    "sku": job.current_sku,
                    "name": job.current_name,
                    "status": "error",
                    "message": result.get("reason", "falhou"),
                })
        except Exception as e:
            job.errors += 1
            job.items.append({
                "product_id": pid,
                "sku": job.current_sku,
                "name": job.current_name,
                "status": "error",
                "message": str(e)[:200],
            })
            await add_log("error", f"Bulk enrich {pid}: {e}")

        job.completed += 1
        await _persist_progress()


async def _run_job(product_ids: List[int], mode: str = "full", order: str = "asc", start_index: int = 0, resumed: bool = False) -> None:
    if not resumed:
        _reset_job(mode, order)
    job.resumed = resumed
    job.total = len(product_ids)
    label = "Fornecedor + Multiloja" if mode == "supplier_stores" else "Enriquecimento"
    await _persist(mode=mode, order=order, selection="ids", state="running", started_at=job.started_at, product_ids=product_ids)

    try:
        import johndrop_products
        if await johndrop_products.is_stale():
            await johndrop_products.refresh()
    except Exception as e:
        await add_log("warning", f"IDs JohnDrop: não foi possível atualizar antes do lote ({str(e)[:100]})")

    try:
        await _process_job_items(product_ids, mode, label, start_index=start_index)
        if job.state == "running":
            job.state = "done"
    except Exception as e:
        job.state = "error"
        job.note = str(e)[:200]
        await add_log("error", f"Bulk enrich crash: {e}")
    finally:
        job.current_sku = None
        job.current_name = None
        job.finished_at = datetime.now(timezone.utc).isoformat()
        await _persist_progress()
        await _notify_finished(label)
        await add_log(
            "info" if job.state == "done" else "warning",
            f"{label} em lote finalizado: {job.success} ok, {job.errors} erros, {job.skipped} pulados",
        )


async def _run_query_job(selection: str, max_items: int, mode: str = "full", order: str = "asc", resumed: bool = False) -> None:
    _reset_job(mode, order)
    job.resumed = resumed
    if resumed:
        job.note = "retomado após reinício do servidor"
    label = "Fornecedor + Multiloja" if mode == "supplier_stores" else "Enriquecimento"
    job.phase = "collecting"
    job.note = "varrendo catálogo " + ("do mais novo para o mais antigo" if order == "desc" else "do mais antigo para o mais novo")
    await _persist(mode=mode, order=order, selection=selection, max_items=max_items, state="running",
                   started_at=job.started_at, phase="collecting", product_ids=[])
    await add_log("info", f"{label}: iniciando varredura do catálogo ({selection}, {order})")

    try:
        import johndrop_products
        if await johndrop_products.is_stale():
            await johndrop_products.refresh()
    except Exception as e:
        await add_log("warning", f"IDs JohnDrop: não foi possível atualizar antes da varredura ({str(e)[:100]})")

    try:
        if selection == "not_enriched":
            product_ids = await collect_not_enriched_ids(max_items=max_items, order=order)
        else:
            product_ids = await collect_all_ids(max_items=max_items, order=order)
        job.total = len(product_ids)
        job.note = f"{job.total} produto(s) encontrados"
        if not product_ids:
            job.state = "done"
            job.items.append({
                "product_id": 0,
                "sku": "—",
                "name": "",
                "status": "success",
                "message": "nenhum produto pendente encontrado",
            })
        else:
            await _process_job_items(product_ids, mode, label)
            if job.state == "running":
                job.state = "done"
    except Exception as e:
        job.state = "error"
        job.note = str(e)[:200]
        await add_log("error", f"{label}: falha ao varrer catálogo — {e}")
    finally:
        job.current_sku = None
        job.current_name = None
        job.finished_at = datetime.now(timezone.utc).isoformat()
        await _persist_progress()
        await _notify_finished(label)
        await add_log(
            "info" if job.state == "done" else "warning",
            f"{label} em lote finalizado: {job.success} ok, {job.errors} erros, {job.skipped} pulados",
        )


async def start(product_ids: List[int], mode: str = "full", order: str = "asc") -> dict:
    if job.state == "running":
        return {"ok": False, "reason": "job em execução"}
    if not product_ids:
        return {"ok": False, "reason": "lista vazia"}
    product_ids = sorted(product_ids, reverse=(order == "desc"))
    job.id = str(uuid.uuid4())
    job._stop = False
    job.state = "running"
    job.mode = mode
    job.order = order
    try:
        job._task = asyncio.create_task(_run_job(product_ids, mode, order))
    except Exception:
        job.state = "error"
        raise
    return {"ok": True, "job_id": job.id, "total": len(product_ids), "mode": mode, "order": order}


async def start_query(selection: str, max_items: int, mode: str = "full", order: str = "asc") -> dict:
    if job.state == "running":
        return {"ok": False, "reason": "job em execução"}
    if selection not in ("not_enriched", "all_products"):
        return {"ok": False, "reason": "selection inválido"}
    job.id = str(uuid.uuid4())
    job._stop = False
    job.state = "running"
    job.mode = mode
    job.order = order
    try:
        job._task = asyncio.create_task(_run_query_job(selection, max_items, mode, order))
    except Exception:
        job.state = "error"
        raise
    return {
        "ok": True,
        "job_id": job.id,
        "total": 0,
        "mode": mode,
        "order": order,
        "phase": "collecting",
        "selection": selection,
    }


async def resume_interrupted() -> Optional[dict]:
    """No boot do servidor: retoma o último lote que estava rodando quando o processo caiu."""
    if job.state == "running":
        return None
    doc = await db.bulk_jobs.find_one({"state": "running"}, sort=[("started_at", -1)])
    if not doc:
        return None
    await db.bulk_jobs.update_many(
        {"state": "running", "job_id": {"$ne": doc["job_id"]}},
        {"$set": {"state": "interrupted"}},
    )
    mode = doc.get("mode") or "full"
    order = doc.get("order") or "asc"
    product_ids = [int(x) for x in (doc.get("product_ids") or [])]
    completed = int(doc.get("completed") or 0)
    job.id = doc["job_id"]
    job._stop = False
    job.mode = mode
    job.order = order
    job.state = "running"
    job.resumed = True
    job.started_at = doc.get("started_at") or datetime.now(timezone.utc).isoformat()
    job.finished_at = None
    job.total = int(doc.get("total") or len(product_ids))
    job.completed = completed
    job.success = int(doc.get("success") or 0)
    job.errors = int(doc.get("errors") or 0)
    job.skipped = int(doc.get("skipped") or 0)
    job.items = list(doc.get("items") or [])
    job.missing_ids = list(doc.get("missing_ids") or [])
    job.note = "retomado após reinício do servidor"
    await add_log("warning", f"Lote {job.id[:8]} retomado após reinício ({completed}/{job.total})")
    if product_ids and completed < len(product_ids):
        job._task = asyncio.create_task(_run_job(product_ids, mode, order, start_index=completed, resumed=True))
    elif product_ids:
        job.state = "done"
        job.finished_at = datetime.now(timezone.utc).isoformat()
        await _persist_progress()
    else:
        job._task = asyncio.create_task(
            _run_query_job(doc.get("selection") or "not_enriched", int(doc.get("max_items") or 500), mode, order, resumed=True)
        )
    return job.to_dict()


async def collect_all_ids(max_items: int = 2000, order: str = "asc") -> List[int]:
    """IDs de todos os produtos pais/simples na ordem pedida."""
    overviews = await _collect_top_level_overviews(max_items=max_items, order=order)
    return [int(it["id"]) for it in overviews if it.get("id")][:max_items]


async def stop() -> dict:
    if job.state != "running":
        return {"ok": False, "reason": "nenhum job em execução"}
    job._stop = True
    return {"ok": True}


async def list_recent_skus(limit: int = 50) -> dict:
    """List the N most recently registered SKUs.

    Pulls from local MongoDB only — fast (<1s for 50 SKUs):
      - `enrich_pending`: queued by JohnDrop bot, contains product_id
      - `product_raw`: stores the raw description per SKU
      - `bling_enriched_cache`: populated after each successful enrichment
        with nome/preco/marca/imagem — used to flag enriched vs pending

    NOTE: we intentionally avoid Bling API calls here — the global Bling
    semaphore serializes requests at ~1/s, which made the older per-SKU
    hydration take 60s+ and hit the ingress timeout. The cache gets us the
    same answer in <100ms.
    """
    from db import db as _db

    limit = max(1, min(int(limit or 50), 200))

    skus: dict = {}

    async for doc in _db.enrich_pending.find(
        {}, {"sku": 1, "raw_title": 1, "queued_at": 1, "status": 1, "product_id": 1, "_id": 0},
    ).sort("queued_at", -1).limit(limit * 2):
        sku = (doc.get("sku") or "").strip()
        if not sku:
            continue
        skus[sku] = {
            "sku": sku,
            "nome": doc.get("raw_title") or "",
            "queue_status": doc.get("status"),
            "product_id": doc.get("product_id"),
            "registered_at": doc.get("queued_at"),
            "source": "enrich_pending",
        }

    async for doc in _db.product_raw.find(
        {}, {"sku": 1, "raw_title": 1, "updated_at": 1, "_id": 0},
    ).sort("updated_at", -1).limit(limit * 2):
        sku = (doc.get("sku") or "").strip()
        if not sku:
            continue
        if sku not in skus:
            skus[sku] = {
                "sku": sku,
                "nome": doc.get("raw_title") or "",
                "queue_status": None,
                "product_id": None,
                "registered_at": doc.get("updated_at"),
                "source": "product_raw",
            }

    ordered = sorted(
        skus.values(),
        key=lambda x: x.get("registered_at") or "",
        reverse=True,
    )[:limit]

    # Bulk-load enriched cache for these SKUs in ONE Mongo query
    sku_list = [e["sku"] for e in ordered]
    cache_map: dict = {}
    if sku_list:
        async for c in _db.bling_enriched_cache.find(
            {"sku": {"$in": sku_list}}, {"_id": 0},
        ):
            cache_map[c.get("sku")] = c

    for entry in ordered:
        cached = cache_map.get(entry["sku"])
        if cached:
            entry["enriched"] = True
            entry["bling_found"] = True
            entry["product_id"] = entry.get("product_id") or cached.get("product_id")
            entry["nome"] = cached.get("nome") or entry.get("nome") or ""
            entry["preco"] = cached.get("preco") or 0
            entry["marca"] = cached.get("marca") or ""
            entry["image_url"] = cached.get("image_url") or ""
        else:
            entry["enriched"] = False
            # If we have product_id from enrich_pending, Bling has the product
            entry["bling_found"] = bool(entry.get("product_id"))

    # FALLBACK: for entries missing product_id (older `product_raw` rows that
    # never went through enrich_pending), do a CAPPED Bling lookup so the UI
    # can show them as selectable. Hard cap = 10 calls (~10s budget given
    # Bling's global Semaphore(1) serialization). Skips entries with explicit
    # TEST_ prefix which are seeded test data without real Bling counterparts.
    missing = [
        e for e in ordered
        if not e.get("product_id") and not (e.get("sku") or "").startswith("TEST_")
    ][:10]
    for entry in missing:
        try:
            resp = await bling_service.bling_request(
                "GET", "/produtos", params={"codigo": entry["sku"], "limite": 5},
            )
            if resp.status_code >= 400:
                continue
            items = (resp.json() or {}).get("data") or []
            target = next(
                (it for it in items
                 if (it.get("codigo") or "").strip().upper() == entry["sku"].upper()),
                None,
            )
            if not target:
                continue
            entry["product_id"] = target.get("id")
            entry["bling_found"] = True
            entry["marca"] = entry.get("marca") or target.get("marca") or ""
            entry["preco"] = entry.get("preco") or target.get("preco") or 0
            # Persist product_id back to enrich_pending for future fast lookups
            await _db.enrich_pending.update_one(
                {"sku": entry["sku"]},
                {"$set": {"product_id": entry["product_id"]}},
            )
        except Exception:
            continue

    return {
        "items": ordered,
        "total": len(ordered),
        "limit": limit,
    }


async def collect_not_enriched_ids(max_items: int = 500, order: str = "asc") -> List[int]:
    """Coleta os produtos pendentes na ordem pedida.

    Pendente = falta qualquer etapa do projeto (conteúdo, ID JohnDrop,
    fornecedor ou multiloja).
    """
    ids: List[int] = []
    overviews = await _collect_top_level_overviews(max_items=5000, order=order)
    for ov in overviews:
        pid = ov.get("id")
        full = await _fetch_full(pid) if pid else None
        if not full:
            continue
        item = await _inspect_product_completion(full)
        if not item["enriched"]:
            ids.append(int(item["id"]))
            if len(ids) >= max_items:
                break
    return ids
