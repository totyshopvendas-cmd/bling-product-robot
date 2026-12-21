"""Bulk Bling enrichment service.

Lets the user select Bling products (or all not-yet-enriched) and re-runs
the LLM enrichment pipeline (short description + 6 or 8 factual bullets + category) on each.

Job state is kept in-memory: only one bulk job runs at a time.
"""
import asyncio
import re
import uuid
from datetime import datetime, timezone
from typing import Optional, List

import bling_service
import bling_enrichment
from db import db
from robot_service import add_log


# ---------------------------------------------------------------- helpers

def _completion_gaps(product: dict) -> list[str]:
    """Return original enrichment fields still missing from a Bling product.

    This is intentionally stricter than the former "has two descriptions and a
    generic brand" rule. Brand may legitimately be the configured store name or
    a manufacturer; what matters is that all TotyShop fields were actually
    applied before the UI labels the product as enriched.
    """
    short = (product.get("descricaoCurta") or "").strip()
    comp = (product.get("descricaoComplementar") or "").replace("<br>", "\n")
    bullets = [line for line in comp.splitlines() if line.strip().lstrip().startswith("-")]
    gaps: list[str] = []
    if len(re.sub(r"<[^>]+>", "", short).strip()) < 20:
        gaps.append("descrição curta")
    if len(bullets) not in (6, 8):
        gaps.append("6 ou 8 bullets")
    if not (product.get("marca") or "").strip():
        gaps.append("marca")
    if str(product.get("condicao") or "") != "1":
        gaps.append("condição novo")
    if (product.get("tipoProducao") or "").strip().upper() != "T":
        gaps.append("produção terceiros")
    gtin = str(product.get("gtin") or "").strip()
    gtin_pack = str(product.get("gtinEmbalagem") or "").strip()
    if gtin not in ("", "0") or gtin_pack not in ("", "0"):
        gaps.append("GTIN limpo")
    if not ((product.get("categoria") or {}).get("id")):
        gaps.append("categoria")
    images = (product.get("midia") or {}).get("imagens") or {}
    if not ((images.get("internas") or []) or (images.get("externas") or [])):
        gaps.append("imagem")
    if (product.get("formato") or "").upper() == "V" and not (product.get("variacoes") or []):
        gaps.append("variações")
    return gaps


def _is_enriched(product: dict) -> bool:
    """True only after all inspectable original enrichment fields are ready."""
    return not _completion_gaps(product)


async def _fetch_full(product_id: int) -> Optional[dict]:
    resp = await bling_service.bling_request("GET", f"/produtos/{product_id}")
    if resp.status_code >= 400:
        return None
    body = resp.json()
    return body.get("data")


async def resolve_product_ids_by_skus(skus: List[str]) -> dict:
    """Resolve exact product SKUs against the real Bling catalog."""
    found: List[dict] = []
    not_found: List[str] = []
    seen_ids: set[int] = set()

    for raw_sku in skus:
        sku = (raw_sku or "").strip()
        if not sku:
            continue
        try:
            resp = await bling_service.bling_request(
                "GET", "/produtos", params={"codigo": sku, "limite": 20},
            )
            if resp.status_code >= 400:
                not_found.append(sku)
                continue
            items = (resp.json() or {}).get("data") or []
            match = next(
                (item for item in items
                 if (item.get("codigo") or "").strip().upper() == sku.upper()),
                None,
            )
            product_id = (match or {}).get("id")
            if not product_id:
                not_found.append(sku)
                continue
            product_id = int(product_id)
            if product_id not in seen_ids:
                found.append({
                    "id": product_id,
                    "sku": (match.get("codigo") or sku).strip(),
                    "name": (match.get("nome") or "").strip(),
                })
                seen_ids.add(product_id)
        except Exception:
            not_found.append(sku)

    return {"found": found, "not_found": not_found}


async def list_products_with_status(
    pagina: int = 1, limite: int = 50, filtro: str = "all", busca: str = "", fast: bool = False
) -> dict:
    """Page through Bling products and tag each as enriched / not enriched.
    Filter values: 'all', 'enriched', 'not_enriched'.

    When `fast=True` (default for UI listing and catalog scans), avoids N
    sequential `GET /produtos/{id}` calls by relying on the single `GET /produtos`
    page + one batch lookup in `db.bling_enriched_cache`. Since a product is
    only considered enriched when its `completion_contract` matches
    `ENRICHMENT_CONTRACT_VERSION`, this produces the same enriched/not_enriched
    classification in ~0.6s per page instead of 60s+.
    """
    params = {"pagina": pagina, "limite": min(max(limite, 1), 100)}
    if busca:
        params["pesquisa"] = busca
    elif fast:
        params["criterio"] = 2  # 2 = Ativos no Bling API v3
    resp = await bling_service.bling_request("GET", "/produtos", params=params)
    if resp.status_code >= 400:
        return {"items": [], "pagina": pagina, "error": resp.text[:200]}
    body = resp.json()
    items_raw = body.get("data") or []

    # The /produtos LIST does NOT return descriptions — we must fetch each item
    # individually to know its enrichment state. To stay under Bling's rate limit,
    # process sequentially (the global semaphore in bling_service already enforces this).
    # Skip variation children BEFORE fetching full product details — Bling's list
    # payload already exposes `idProdutoPai`, avoiding ~65-80% wasted API calls.
    candidates = [
        it for it in items_raw
        if not (it.get("idProdutoPai") or (it.get("produtoPai") or {}).get("id"))
    ]
    candidate_ids = [it.get("id") for it in candidates if it.get("id")]
    cache_map: dict = {}
    if candidate_ids:
        try:
            async for c in db.bling_enriched_cache.find(
                {"product_id": {"$in": candidate_ids}},
                {"_id": 0, "product_id": 1, "completion_contract": 1, "marca": 1, "nome": 1, "preco": 1},
            ):
                if c.get("product_id") is not None:
                    cache_map[c["product_id"]] = c
        except Exception:
            cache_map = {}

    enriched_items: List[dict] = []
    for it in candidates:
        pid = it.get("id")
        cache = cache_map.get(pid) if pid else None
        verified = (cache or {}).get("completion_contract") == bling_enrichment.ENRICHMENT_CONTRACT_VERSION

        if fast:
            short_txt = re.sub(r"<[^>]+>", "", str(it.get("descricaoCurta") or "")).strip()
            gaps: list[str] = []
            if not verified:
                if len(short_txt) < 20:
                    gaps.append("descrição curta")
                gaps.append("fornecedor/variações não verificados")
            is_enr = verified
            enriched_items.append({
                "id": pid,
                "codigo": it.get("codigo") or "",
                "nome": (cache or {}).get("nome") or it.get("nome") or "",
                "preco": it.get("preco") or (cache or {}).get("preco") or 0,
                "situacao": it.get("situacao") or "",
                "enriched": is_enr,
                "completion_gaps": gaps,
                "marca": (cache or {}).get("marca") or it.get("marca") or "",
                "categoria_id": (it.get("categoria") or {}).get("id"),
            })
            continue

        full = await _fetch_full(pid) if pid else None
        product = full or it
        # Children inherit their parent metadata and must never be sent through
        # the parent-enrichment flow as independent products. They are created
        # and stocked by bling_variations with their own source codes instead.
        if ((product.get("produtoPai") or {}).get("id")):
            continue
        gaps = _completion_gaps(product)
        # The detailed Bling product response does not reliably expose the
        # supplier relation/source code, nor enough information to prove every
        # requested variation was saved. The cache is written only after the
        # shared pipeline verifies those steps. Old cache rows (without this
        # version marker) intentionally remain pending for a safe re-check.
        if not verified:
            gaps.append("fornecedor/variações não verificados")
        is_enr = not gaps
        enriched_items.append({
            "id": pid,
            "codigo": product.get("codigo") or it.get("codigo") or "",
            "nome": product.get("nome") or it.get("nome") or "",
            "preco": product.get("preco") or it.get("preco") or 0,
            "situacao": product.get("situacao") or it.get("situacao") or "",
            "enriched": is_enr,
            "completion_gaps": gaps,
            "marca": product.get("marca") or "",
            "categoria_id": (product.get("categoria") or {}).get("id"),
        })

    if filtro == "enriched":
        enriched_items = [p for p in enriched_items if p["enriched"]]
    elif filtro == "not_enriched":
        enriched_items = [p for p in enriched_items if not p["enriched"]]

    return {
        "items": enriched_items,
        "pagina": pagina,
        "limite": limite,
        "filtro": filtro,
        "has_more": len(items_raw) >= params["limite"],
    }


# ---------------------------------------------------------------- job state

class BulkJob:
    def __init__(self) -> None:
        self.id: Optional[str] = None
        self.state: str = "idle"  # idle | running | stopped | done | error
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
        self._stop = False
        self._task: Optional[asyncio.Task] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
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
        }


job = BulkJob()


# ---------------------------------------------------------------- runners

async def _enrich_one(product_id: int) -> dict:
    """Fetch a single product from Bling, then run the standard enrichment flow.
    Uses the Bling product's nome as title. raw_description comes from the
    `descricao` field if present, otherwise enrich_product_by_sku falls back to
    the persisted `product_raw` Mongo collection (saved by the JohnDrop bot)."""
    full = await _fetch_full(product_id)
    if not full:
        return {"ok": False, "reason": "produto não encontrado no Bling"}
    sku = (full.get("codigo") or "").strip()
    name = (full.get("nome") or "").strip()
    if ((full.get("produtoPai") or {}).get("id")):
        return {
            "ok": True,
            "skip_enrichment": True,
            "reason": "variação filha herda o enriquecimento do produto pai",
        }
    # Prefer the RAW description from JohnDrop (the only place variation text
    # lives). `descricaoCurta`/`descricaoComplementar` are already enriched and
    # don't contain the variation phrases.
    raw_desc = (full.get("descricao") or "").strip()
    if not sku:
        return {"ok": False, "reason": "produto sem SKU"}
    # The native JohnDrop→Bling integration can expose the product before its
    # gallery and stock arrive. Give that sync a short, bounded window before
    # enriching; otherwise the batch would immediately report "imagem não
    # sincronizada" and the empty variation-image repair could never run.
    images = (full.get("midia") or {}).get("imagens") or {}
    saldo = (full.get("estoque") or {}).get("saldoVirtualTotal") or 0
    if not ((images.get("internas") or []) or (images.get("externas") or [])) and not saldo:
        full = await bling_enrichment._wait_for_johndrop_sync(
            product_id, sku, max_attempts=4, delay_s=15.0,
        ) or full
        name = (full.get("nome") or name).strip()
        raw_desc = (full.get("descricao") or raw_desc).strip()
    # Pass empty raw_desc when Bling has nothing — enrich_product_by_sku will
    # look up the persisted version from Mongo (product_raw collection).
    result = await bling_enrichment.enrich_product_by_sku(
        sku, name, raw_desc, wait_for_product=False,
    )
    if result.get("ok"):
        post = await bling_enrichment.run_post_enrichment_actions(sku, result)
        result["stock_sync_after_enrichment"] = post.get("stock_sync")
        result["image_archive"] = post.get("image_archive")
    return result


async def _run_job(product_ids: List[int]) -> None:
    job.state = "running"
    job.total = len(product_ids)
    job.completed = 0
    job.success = 0
    job.errors = 0
    job.skipped = 0
    job.items = []
    job.started_at = datetime.now(timezone.utc).isoformat()
    job.finished_at = None
    await add_log("info", f"Enriquecimento em lote iniciado: {job.total} produtos")

    try:
        for pid in product_ids:
            if job._stop:
                job.state = "stopped"
                await add_log("warning", "Enriquecimento em lote interrompido pelo usuário")
                break
            # Preview current item
            preview = await _fetch_full(pid) or {}
            job.current_sku = (preview.get("codigo") or "").strip() or str(pid)
            job.current_name = (preview.get("nome") or "").strip()[:80]

            # NOTE: previously we skipped products already marked as enriched
            # (marca=Generica + descricaoCurta). That broke the use case of
            # re-running enrichment to CREATE VARIATIONS on previously-enriched
            # products. Now we always re-run — enrich_product_by_sku is
            # idempotent and rerunning gives a chance to create variations
            # from the persisted `product_raw` data.

            try:
                result = await _enrich_one(pid)
                if result.get("skip_enrichment"):
                    job.skipped += 1
                    job.items.append({
                        "product_id": pid,
                        "sku": job.current_sku,
                        "name": job.current_name,
                        "status": "skipped",
                        "message": result.get("reason", "variação filha herda o produto pai"),
                    })
                elif result.get("ok"):
                    job.success += 1
                    job.items.append({
                        "product_id": pid,
                        "sku": job.current_sku,
                        "name": job.current_name,
                        "status": "success",
                        "message": (
                            f"enriquecido + {result.get('variations_created', 0)} variações"
                            if result.get("variations_created") else "enriquecido"
                        ),
                    })
                else:
                    job.errors += 1
                    reason = result.get("reason", "falhou")
                    job.items.append({
                        "product_id": pid,
                        "sku": job.current_sku,
                        "name": job.current_name,
                        "status": "error",
                        "message": reason,
                    })
                    if result.get("needs_ai_retry") and "nenhuma chave de ia" in reason.lower():
                        job.completed += 1
                        job.state = "error"
                        await add_log(
                            "warning",
                            "Enriquecimento em lote interrompido: nenhuma chave de IA configurada em Configurações → Inteligência Artificial",
                        )
                        break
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
        else:
            job.state = "done"
    except Exception as e:
        job.state = "error"
        await add_log("error", f"Bulk enrich crash: {e}")
    finally:
        job.current_sku = None
        job.current_name = None
        job.finished_at = datetime.now(timezone.utc).isoformat()
        await add_log(
            "info" if job.state == "done" else "warning",
            f"Enriquecimento em lote finalizado: {job.success} ok, {job.errors} erros, {job.skipped} pulados",
        )


async def start(product_ids: List[int]) -> dict:
    if job.state == "running":
        return {"ok": False, "reason": "job em execução"}
    if not product_ids:
        return {"ok": False, "reason": "lista vazia"}
    job.id = str(uuid.uuid4())
    job._stop = False
    job._task = asyncio.create_task(_run_job(product_ids))
    return {"ok": True, "job_id": job.id, "total": len(product_ids)}


async def _run_sku_resolution_and_enrich(skus: List[str]) -> None:
    """Resolve a user SKU list in the background, then runs the same job."""
    job.state = "running"
    job.total = 0
    job.completed = 0
    job.success = 0
    job.errors = 0
    job.skipped = 0
    job.items = []
    job.started_at = datetime.now(timezone.utc).isoformat()
    job.finished_at = None
    job.current_sku = "Consulta de SKUs"
    job.current_name = "Localizando os produtos no catálogo Bling..."
    await add_log("info", f"Enriquecimento por SKU iniciado: consultando {len(skus)} SKU(s) na Bling")

    try:
        resolved = await resolve_product_ids_by_skus(skus)
        found = resolved.get("found") or []
        not_found = resolved.get("not_found") or []
        ids = [int(item["id"]) for item in found if item.get("id")]
        if ids:
            await _run_job(list(dict.fromkeys(ids)))
        else:
            job.state = "done"
            job.finished_at = datetime.now(timezone.utc).isoformat()

        # Keep unresolved SKUs visible in the same real job report. They are
        # not sent to the enrichment flow because no Bling product was found.
        for sku in not_found:
            job.errors += 1
            job.items.append({
                "sku": sku,
                "status": "error",
                "message": "SKU não encontrado no Bling",
            })
        if not_found:
            job.total += len(not_found)
            await add_log("warning", f"Enriquecimento por SKU: {len(not_found)} SKU(s) não encontrado(s) na Bling")
    except Exception as exc:
        job.state = "error"
        job.current_sku = None
        job.current_name = None
        job.finished_at = datetime.now(timezone.utc).isoformat()
        await add_log("error", f"Consulta de SKUs para lote falhou: {exc}")
    finally:
        job.current_sku = None
        job.current_name = None
        if not job.finished_at:
            job.finished_at = datetime.now(timezone.utc).isoformat()


async def start_by_skus(skus: List[str]) -> dict:
    if job.state == "running":
        return {"ok": False, "reason": "job em execução"}
    if not skus:
        return {"ok": False, "reason": "lista de SKUs vazia"}
    job.id = str(uuid.uuid4())
    job._stop = False
    job._task = asyncio.create_task(_run_sku_resolution_and_enrich(skus))
    return {"ok": True, "job_id": job.id, "total": 0, "scanning": True}


async def _run_scan_and_enrich(max_items: int, extra_ids: Optional[List[int]] = None) -> None:
    """Varre o catálogo Bling em segundo plano e enriquece os pendentes sem estourar timeout HTTP."""
    job.state = "running"
    job.total = 0
    job.completed = 0
    job.success = 0
    job.errors = 0
    job.skipped = 0
    job.items = []
    job.started_at = datetime.now(timezone.utc).isoformat()
    job.finished_at = None
    job.current_sku = "Varredura"
    job.current_name = "Varrendo catálogo Bling para encontrar não enriquecidos..."
    await add_log("info", f"Enriquecimento em lote: varrendo até {max_items} produtos não enriquecidos no Bling")

    try:
        seen = set()
        ids: List[int] = []
        for raw_id in (extra_ids or []):
            pid = int(raw_id)
            if pid not in seen:
                ids.append(pid)
                seen.add(pid)

        pagina = 1
        while pagina < 50 and len(ids) < max_items:
            if job._stop:
                job.state = "stopped"
                job.current_sku = None
                job.current_name = None
                job.finished_at = datetime.now(timezone.utc).isoformat()
                await add_log("warning", "Varredura do enriquecimento em lote interrompida pelo usuário")
                return
            job.current_sku = f"Pág. {pagina}"
            job.current_name = f"Varrendo catálogo Bling ({len(ids)}/{max_items} encontrados)..."
            data = await list_products_with_status(pagina=pagina, limite=100, filtro="not_enriched", fast=True)
            for it in data.get("items", []):
                if it.get("id"):
                    pid = int(it["id"])
                    if pid not in seen:
                        ids.append(pid)
                        seen.add(pid)
                        if len(ids) >= max_items:
                            break
            if not data.get("has_more"):
                break
            pagina += 1

        if not ids:
            job.state = "done"
            job.current_sku = None
            job.current_name = None
            job.finished_at = datetime.now(timezone.utc).isoformat()
            await add_log("info", "Enriquecimento em lote: nenhum produto não enriquecido encontrado")
            return

        await _run_job(ids)
    except Exception as e:
        job.state = "error"
        job.current_sku = None
        job.current_name = None
        job.finished_at = datetime.now(timezone.utc).isoformat()
        await add_log("error", f"Bulk enrich scan crash: {e}")


async def start_all_not_enriched(max_items: int = 200, extra_ids: Optional[List[int]] = None) -> dict:
    if job.state == "running":
        return {"ok": False, "reason": "job em execução"}
    capped = max(1, min(int(max_items or 200), 1000))
    job.id = str(uuid.uuid4())
    job.state = "running"
    job.current_sku = "Varredura"
    job.current_name = "Varrendo catálogo Bling para encontrar não enriquecidos..."
    job._stop = False
    job._task = asyncio.create_task(_run_scan_and_enrich(capped, extra_ids))
    return {"ok": True, "job_id": job.id, "total": 0, "scanning": True, "max_items": capped}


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


async def collect_not_enriched_ids(max_items: int = 500) -> List[int]:
    """Walk through Bling pages collecting IDs of products that are NOT yet enriched."""
    ids: List[int] = []
    pagina = 1
    while pagina < 50 and len(ids) < max_items:
        data = await list_products_with_status(pagina=pagina, limite=100, filtro="not_enriched", fast=True)
        for it in data.get("items", []):
            if it.get("id"):
                ids.append(int(it["id"]))
                if len(ids) >= max_items:
                    break
        if not data.get("has_more"):
            break
        pagina += 1
    return ids
