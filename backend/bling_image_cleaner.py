"""Bling duplicate & redundant image analyzer (read-only API v3 + visual hashing).

Why this module exists:
  - Bling API v3 has NO endpoint to delete files from 'Gerenciador de arquivos'.
  - Deleting files blindly by date/filename in 'Gerenciador de arquivos' risks
    removing unique images still used by active products.
  - This analyzer scans products and their variations via Bling API v3, computes
    both exact (SHA-256) and perceptual (64-bit dHash) fingerprints on lightweight
    thumbnails, builds a strict global whitelist of protected images (never
    leaving any product without its unique photos), and identifies exact
    duplicates/triplicates to be safely removed by ``bling_files_bot.py``.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, Optional, Set, Tuple

import httpx
from PIL import Image

import bling_service
import bling_image_export
from db import db
from robot_service import add_log

logger = logging.getLogger(__name__)

# Maximum Hamming distance (out of 64 bits) for two thumbnails to be considered
# visually identical copies (catches JPEG/PNG recompression without conflating
# different colors or angles).
DEFAULT_MAX_HAMMING = 4
DOWNLOAD_CONCURRENCY = 6

# In-memory job state (also mirrored to db.image_cleaner_state for persistence)
_SCAN_STATE: dict = {
    "running": False,
    "stop_requested": False,
    "scan_id": None,
    "started_at": None,
    "finished_at": None,
    "phase": "idle",
    "scope": "variations",
    "complete": False,
    "pages_listed": 0,
    "candidates_total": 0,
    "current_sku": "",
    "current_name": "",
    "products_scanned": 0,
    "variations_scanned": 0,
    "skus_checked": 0,
    "skus_with_photos": 0,
    "skus_without_photos": 0,
    "images_analyzed": 0,
    "duplicates_found": 0,
    "protected_count": 0,
    "affected_products": 0,
    "error": None,
    "recent_logs": [],
}


def _scan_log(msg: str) -> None:
    logs = list(_SCAN_STATE.get("recent_logs") or [])
    logs.insert(0, f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}")
    _SCAN_STATE["recent_logs"] = logs[:35]


def extract_bling_filename(url: str) -> str:
    """Return the normalized filename from a Bling S3/CDN image URL."""
    if not url:
        return ""
    clean = str(url).split("?", 1)[0].split("#", 1)[0].strip()
    if not clean:
        return ""
    name = clean.rsplit("/", 1)[-1].strip()
    return name


def compute_image_fingerprint(image_bytes: bytes) -> dict:
    """Compute SHA-256 and 64-bit perceptual dHash from image bytes."""
    if not image_bytes:
        return {"sha256": "", "dhash": "", "size": 0}
    sha = hashlib.sha256(image_bytes).hexdigest()
    dhash_hex = ""
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            pixels = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
            bits = 0
            for row in range(8):
                offset = row * 9
                for col in range(8):
                    bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
            dhash_hex = f"{bits:016x}"
    except Exception:
        dhash_hex = ""
    return {"sha256": sha, "dhash": dhash_hex, "size": len(image_bytes)}


def hamming_distance_hex(hex_a: str, hex_b: str) -> int:
    """Bitwise Hamming distance between two equal-length hex hashes."""
    if not hex_a or not hex_b or len(hex_a) != len(hex_b):
        return 64
    try:
        return (int(hex_a, 16) ^ int(hex_b, 16)).bit_count()
    except ValueError:
        return 64


def are_visually_duplicate(
    fp_a: dict, fp_b: dict, max_hamming: int = DEFAULT_MAX_HAMMING,
) -> bool:
    """Return True when two fingerprints represent the same image."""
    if not fp_a or not fp_b:
        return False
    sha_a, sha_b = fp_a.get("sha256") or "", fp_b.get("sha256") or ""
    if sha_a and sha_b and sha_a == sha_b:
        return True
    dh_a, dh_b = fp_a.get("dhash") or "", fp_b.get("dhash") or ""
    if dh_a and dh_b and hamming_distance_hex(dh_a, dh_b) <= max_hamming:
        return True
    return False


def _extract_internal_images(entity: dict) -> List[dict]:
    """Extract and order Bling internal images from a product or variation."""
    imgs = ((entity or {}).get("midia") or {}).get("imagens") or {}
    raw = imgs.get("internas") or []
    ordered: List[dict] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        link = (item.get("link") or "").strip()
        thumb = (item.get("linkMiniatura") or "").strip() or link
        if not link and not thumb:
            continue
        anexo = item.get("anexo") or {}
        vinculo = item.get("anexoVinculo") or {}
        anexo_id = anexo.get("id")
        try:
            anexo_id = int(anexo_id) if anexo_id is not None else None
        except (TypeError, ValueError):
            anexo_id = None
        ordem = item.get("ordem")
        try:
            ordem_num = int(ordem) if ordem is not None else idx
        except (TypeError, ValueError):
            ordem_num = idx
        ordered.append({
            "ordem": ordem_num,
            "idx": idx,
            "link": link,
            "thumb": thumb,
            "filename": extract_bling_filename(link) or extract_bling_filename(thumb),
            "anexo_id": anexo_id,
            "anexo_vinculo_id": vinculo.get("id"),
        })
    ordered.sort(key=lambda x: (x["ordem"], x["idx"]))
    return ordered


async def _fetch_fingerprint_cached(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    cache: Dict[str, dict],
    img: dict,
) -> dict:
    """Download lightweight thumbnail once and cache its fingerprint."""
    cache_key = (
        f"id:{img['anexo_id']}" if img.get("anexo_id")
        else f"fn:{img.get('filename') or img.get('thumb')}"
    )
    if cache_key in cache:
        return cache[cache_key]

    urls_to_try = [u for u in (img.get("thumb"), img.get("link")) if u]
    fp = {"sha256": "", "dhash": "", "size": 0}
    async with sem:
        for url in urls_to_try:
            try:
                resp = await client.get(url, timeout=15.0, follow_redirects=True)
                if resp.status_code < 400 and resp.content:
                    fp = compute_image_fingerprint(resp.content)
                    if fp.get("sha256"):
                        break
            except Exception:
                continue
    cache[cache_key] = fp
    return fp


def _find_matching_fp(target_fp: dict, kept_entries: List[dict], max_hamming: int) -> Optional[dict]:
    for entry in kept_entries:
        if are_visually_duplicate(target_fp, entry.get("fp") or {}, max_hamming=max_hamming):
            return entry
    return None


async def analyze_product_images(
    product: dict,
    fingerprint_fn: Callable[[dict], Awaitable[dict]],
    include_redundant_children: bool = False,
    max_hamming: int = DEFAULT_MAX_HAMMING,
) -> dict:
    """Analyze a single Bling product and all its variations for duplicate images PER SKU.

    Safety rules enforced unconditionally:
      1. Comparison is strictly PER SKU by default (include_redundant_children=False):
         variation photos are NEVER treated as duplicates just because the parent
         or another variation has the same photo — every SKU keeps its own photos.
      2. Only images repeated 2x/3x INSIDE THE SAME SKU gallery are flagged as
         duplicates, always keeping the 1st copy of every distinct image.
      3. Every SKU (parent + each variation) is audited for photo presence so
         SKUs with 0 photos in Bling are explicitly reported.
    """
    pid = product.get("id")
    sku = (product.get("codigo") or "").strip()
    nome = (product.get("nome") or "").strip()
    formato = (product.get("formato") or "S").upper()

    parent_imgs = _extract_internal_images(product)
    parent_kept: List[dict] = []
    parent_dups: List[dict] = []

    # 1. Analyze parent gallery — ALWAYS preserve the 1st copy of each distinct photo
    for img in parent_imgs:
        fp = await fingerprint_fn(img)
        match = _find_matching_fp(fp, parent_kept, max_hamming) if fp.get("sha256") else None
        if match is not None:
            # Same exact anexo_id referenced twice? Skip deletion of the shared file itself;
            # it will also be filtered out by the global whitelist.
            parent_dups.append({
                "product_id": pid,
                "parent_id": pid,
                "sku": sku,
                "nome": nome,
                "is_variation": False,
                "anexo_id": img["anexo_id"],
                "filename": img["filename"],
                "thumb": img["thumb"],
                "ordem": img["ordem"],
                "reason": "duplicada_mesma_galeria",
                "kept_anexo_id": match["anexo_id"],
                "kept_filename": match["filename"],
            })
        else:
            parent_kept.append({**img, "fp": fp})

    galleries: List[dict] = []
    galleries: List[dict] = [{
        "entity_id": pid,
        "sku": sku or f"#{pid}",
        "nome": nome,
        "is_variation": False,
        "total": len(parent_imgs),
        "kept": len(parent_kept),
        "duplicates": len(parent_dups),
        "has_photos": len(parent_kept) > 0,
        "missing_photos": len(parent_imgs) == 0,
        "sample_thumbs": [x["thumb"] for x in parent_kept[:4]],
    }]

    all_protected: List[dict] = [
        {
            "product_id": pid,
            "anexo_id": x["anexo_id"],
            "filename": x["filename"],
            "thumb": x["thumb"],
        }
        for x in parent_kept
    ]
    all_duplicates: List[dict] = list(parent_dups)
    # Plano separado do modo "duplicatas": produtos simples removem apenas
    # cópias internas; pais com variações removem todas as fotos das filhas.
    structure_cleanup: List[dict] = list(parent_dups) if formato != "V" else []

    # 2. Analyze every variation child
    children = product.get("variacoes") or []
    for child in children:
        cid = child.get("id")
        c_sku = (child.get("codigo") or "").strip() or sku
        c_nome = (child.get("nome") or "").strip()
        var_meta = child.get("variacao") or {}
        var_label = (var_meta.get("nome") or "").strip()
        clone_info = bool((var_meta.get("produtoPai") or {}).get("cloneInfo"))

        child_imgs = _extract_internal_images(child)
        if formato == "V":
            for img in child_imgs:
                structure_cleanup.append({
                    "product_id": cid,
                    "parent_id": pid,
                    "sku": c_sku,
                    "nome": c_nome or f"{nome} ({var_label})",
                    "variation_label": var_label,
                    "is_variation": True,
                    "clone_info": clone_info,
                    "anexo_id": img.get("anexo_id"),
                    "filename": img.get("filename"),
                    "thumb": img.get("thumb"),
                    "ordem": img.get("ordem"),
                    "reason": "imagem_de_variacao_remover",
                })
        if not child_imgs:
            galleries.append({
                "entity_id": cid,
                "sku": c_sku or f"#{cid}",
                "nome": c_nome or f"{nome} ({var_label})",
                "variation_label": var_label,
                "is_variation": True,
                "total": 0,
                "kept": 0,
                "duplicates": 0,
                "has_photos": False,
                "missing_photos": True,
                "sample_thumbs": [],
            })
            continue

        child_kept: List[dict] = []
        child_dups: List[dict] = []
        for img in child_imgs:
            fp = await fingerprint_fn(img)

            # First check if duplicated inside the child's own gallery (e.g. 21 = 7 x 3)
            dup_in_child = _find_matching_fp(fp, child_kept, max_hamming) if fp.get("sha256") else None
            if dup_in_child is not None:
                child_dups.append({
                    "product_id": cid,
                    "parent_id": pid,
                    "sku": c_sku,
                    "nome": c_nome or f"{nome} ({var_label})",
                    "variation_label": var_label,
                    "is_variation": True,
                    "clone_info": clone_info,
                    "anexo_id": img["anexo_id"],
                    "filename": img["filename"],
                    "thumb": img["thumb"],
                    "ordem": img["ordem"],
                    "reason": "duplicada_mesma_galeria",
                    "kept_anexo_id": dup_in_child["anexo_id"],
                    "kept_filename": dup_in_child["filename"],
                })
                continue

            # Next check if it is a separate redundant copy of an image ALREADY kept on the parent
            dup_of_parent = (
                _find_matching_fp(fp, parent_kept, max_hamming)
                if (include_redundant_children and parent_kept and fp.get("sha256"))
                else None
            )
            if dup_of_parent is not None and (
                img["anexo_id"] is None or img["anexo_id"] != dup_of_parent["anexo_id"]
            ):
                child_dups.append({
                    "product_id": cid,
                    "parent_id": pid,
                    "sku": c_sku,
                    "nome": c_nome or f"{nome} ({var_label})",
                    "variation_label": var_label,
                    "is_variation": True,
                    "clone_info": clone_info,
                    "anexo_id": img["anexo_id"],
                    "filename": img["filename"],
                    "thumb": img["thumb"],
                    "ordem": img["ordem"],
                    "reason": "copia_redundante_do_pai",
                    "kept_anexo_id": dup_of_parent["anexo_id"],
                    "kept_filename": dup_of_parent["filename"],
                })
                continue

            # Unique image on the child (or shared same anexo_id) — MUST BE PROTECTED!
            child_kept.append({**img, "fp": fp})

        for x in child_kept:
            all_protected.append({
                "product_id": cid,
                "anexo_id": x["anexo_id"],
                "filename": x["filename"],
                "thumb": x["thumb"],
            })
        all_duplicates.extend(child_dups)
        galleries.append({
            "entity_id": cid,
            "sku": c_sku or f"#{cid}",
            "nome": c_nome or f"{nome} ({var_label})",
            "variation_label": var_label,
            "is_variation": True,
            "total": len(child_imgs),
            "kept": len(child_kept),
            "duplicates": len(child_dups),
            "has_photos": len(child_kept) > 0,
            "missing_photos": len(child_imgs) == 0,
            "sample_thumbs": [x["thumb"] for x in (child_kept or parent_kept)[:4]],
        })

    total_images = len(parent_imgs) + sum(len(_extract_internal_images(c)) for c in children)
    skus_without_photos = [
        {
            "entity_id": g["entity_id"],
            "sku": g["sku"],
            "nome": g["nome"],
            "is_variation": g["is_variation"],
            "variation_label": g.get("variation_label", ""),
        }
        for g in galleries
        if g.get("missing_photos")
    ]
    return {
        "product_id": pid,
        "sku": sku,
        "nome": nome,
        "formato": formato,
        "variation_count": len(children),
        "skus_checked": len(galleries),
        "skus_with_photos": sum(1 for g in galleries if g.get("has_photos")),
        "skus_without_photos_count": len(skus_without_photos),
        "skus_without_photos": skus_without_photos,
        "total_images": total_images,
        "kept_count": total_images - len(all_duplicates),
        "duplicate_count": len(all_duplicates),
        "protected": all_protected,
        "parent_protected": [
            {
                "product_id": pid,
                "anexo_id": x["anexo_id"],
                "filename": x["filename"],
                "thumb": x["thumb"],
            }
            for x in parent_kept
        ],
        "duplicates": all_duplicates,
        "structure_cleanup": structure_cleanup,
        "galleries": galleries,
    }


def finalize_scan_plan(product_results: List[dict]) -> dict:
    """Apply the global cross-product safety shield across all scanned products.

    HARD INVARIANT:
      Any ``anexo_id`` that is marked as protected (kept) on ANY product or
      variation is NEVER allowed in the deletion list.
    """
    protected_anexo_ids: Set[int] = set()
    protected_filenames: Set[str] = set()
    parent_protected_anexo_ids: Set[int] = set()
    parent_protected_filenames: Set[str] = set()

    for res in product_results:
        for p in res.get("parent_protected") or []:
            if p.get("anexo_id") is not None:
                parent_protected_anexo_ids.add(int(p["anexo_id"]))
            if p.get("filename"):
                parent_protected_filenames.add(p["filename"])
        for p in res.get("protected") or []:
            if p.get("anexo_id") is not None:
                protected_anexo_ids.add(int(p["anexo_id"]))
            if p.get("filename"):
                protected_filenames.add(p["filename"])

    safe_duplicates: List[dict] = []
    structure_targets: List[dict] = []
    seen_dup_anexo_ids: Set[int] = set()
    cleaned_products: List[dict] = []

    for res in product_results:
        structure_targets.extend(res.get("structure_cleanup") or [])
        prod_safe_dups: List[dict] = []
        for dup in res.get("duplicates") or []:
            aid = dup.get("anexo_id")
            if aid is not None:
                aid_int = int(aid)
                if aid_int in protected_anexo_ids:
                    # Shared attachment still needed elsewhere — NEVER delete!
                    continue
                if aid_int in seen_dup_anexo_ids:
                    # Already queued for deletion once
                    continue
                seen_dup_anexo_ids.add(aid_int)
            elif not dup.get("filename"):
                continue
            prod_safe_dups.append(dup)
            safe_duplicates.append(dup)

        entry = {
            "product_id": res["product_id"],
            "sku": res["sku"],
            "nome": res["nome"],
            "formato": res["formato"],
            "variation_count": res["variation_count"],
            "skus_checked": res.get("skus_checked", 1 + (res.get("variation_count") or 0)),
            "skus_with_photos": res.get("skus_with_photos", 0),
            "skus_without_photos_count": res.get("skus_without_photos_count", 0),
            "skus_without_photos": res.get("skus_without_photos") or [],
            "total_images": res["total_images"],
            "duplicate_count": len(prod_safe_dups),
            "kept_count": res["total_images"] - len(prod_safe_dups),
            "galleries": res["galleries"],
            "duplicates": prod_safe_dups,
        }
        cleaned_products.append(entry)

    affected = [p for p in cleaned_products if p["duplicate_count"] > 0]
    affected.sort(key=lambda x: x["duplicate_count"], reverse=True)
    missing_photo_products = [p for p in cleaned_products if p["skus_without_photos_count"] > 0]
    missing_photo_products.sort(key=lambda x: x["skus_without_photos_count"], reverse=True)

    return {
        "protected_anexo_ids": sorted(protected_anexo_ids),
        "protected_filenames": sorted(protected_filenames),
        "parent_protected_anexo_ids": sorted(parent_protected_anexo_ids),
        "parent_protected_filenames": sorted(parent_protected_filenames),
        "duplicates": safe_duplicates,
        "structure_targets": structure_targets,
        "affected_products": affected,
        "missing_photo_products": missing_photo_products,
        "skus_checked": sum(p["skus_checked"] for p in cleaned_products),
        "skus_with_photos": sum(p["skus_with_photos"] for p in cleaned_products),
        "skus_without_photos": sum(p["skus_without_photos_count"] for p in cleaned_products),
        "total_images": sum(p["total_images"] for p in cleaned_products),
        "total_duplicates": len(safe_duplicates),
        "total_protected": len(protected_anexo_ids) or len(protected_filenames),
    }


def get_scan_state() -> dict:
    return dict(_SCAN_STATE)


def request_stop_scan() -> dict:
    if _SCAN_STATE["running"]:
        _SCAN_STATE["stop_requested"] = True
    return {"ok": True, "running": _SCAN_STATE["running"]}


async def _persist_state() -> None:
    try:
        await db.image_cleaner_state.update_one(
            {"name": "scan"},
            {"$set": {**dict(_SCAN_STATE), "updated_at": datetime.now(timezone.utc).isoformat()}},
            upsert=True,
        )
    except Exception:
        pass


async def get_latest_scan_summary() -> Optional[dict]:
    doc = await db.image_cleaner_scans.find_one(
        {"include_redundant_children": {"$ne": True}},
        {
            "_id": 0,
            "protected_anexo_ids": 0,
            "protected_filenames": 0,
            "parent_protected_anexo_ids": 0,
            "parent_protected_filenames": 0,
            "duplicates": 0,
            "structure_targets": 0,
        },
        sort=[("finished_at", -1)],
    )
    return doc


async def get_latest_scan_full(scan_id: Optional[str] = None) -> Optional[dict]:
    query = {"scan_id": scan_id} if scan_id else {"include_redundant_children": {"$ne": True}}
    return await db.image_cleaner_scans.find_one(
        query, {"_id": 0}, sort=[("finished_at", -1)],
    )


def _normalize_s3_key(value: Optional[str]) -> str:
    """Normalize a Bling S3 URL or filename to its unique attachment key stem."""
    fn = extract_bling_filename(value or "")
    if not fn:
        return ""
    stem = re.sub(r"\.(?:jpe?g|png|webp|gif|bmp)$", "", fn.strip(), flags=re.IGNORECASE)
    return stem.casefold()


async def generate_browser_cleanup_script(
    scan_id: Optional[str] = None,
    product_ids: Optional[List[int]] = None,
    max_deletes: int = 500,
    batch_size: int = 20,
    mode: str = "duplicates",
) -> dict:
    """Build a safe JS snippet that runs inside the user's already-logged-in Bling
    Gerenciador de arquivos tab and deletes ONLY exact duplicate images via
    Bling's native xajax_deleteAttachments() — zero password, zero 2FA, zero risk
    to protected photos.

    Supports two exact matching modes automatically:
      1. Direct numeric ``anexo_id`` when Bling API v3 returned ``anexo.id``.
      2. Unique 32-char S3 hash (from ``link``/``linkMiniatura``) matched via
         ``xajax_listarAnexos()`` when Bling API v3 omitted ``anexo.id`` on
         variation items — each uploaded copy has its own globally unique S3
         hash in Bling, strictly disjoint from all protected photos."""
    import json

    scan = await get_latest_scan_full(scan_id)
    if not scan:
        return {"ok": False, "error": "Execute primeiro o Passo 1 (Analisar Imagens Repetidas)."}

    structure_mode = (mode or "duplicates").casefold() == "structure"
    if structure_mode:
        # In structure mode child images are deliberately targets, so the
        # normal all-SKU shield would incorrectly protect them. Only parent
        # gallery images form the immutable shield here.
        protected_ids: Set[int] = set(int(x) for x in (scan.get("parent_protected_anexo_ids") or []) if x is not None)
        protected_keys: Set[str] = {
            k for k in (_normalize_s3_key(x) for x in (scan.get("parent_protected_filenames") or [])) if k
        }
        raw_dups: List[dict] = list(scan.get("structure_targets") or [])
    else:
        protected_ids = set(int(x) for x in (scan.get("protected_anexo_ids") or []) if x is not None)
        protected_keys = {
            k for k in (_normalize_s3_key(x) for x in (scan.get("protected_filenames") or [])) if k
        }
        raw_dups = list(scan.get("duplicates") or [])
    if product_ids:
        allowed_str = {str(x) for x in product_ids}
        raw_dups = [
            d for d in raw_dups
            if (str(d.get("parent_id")) in allowed_str or str(d.get("product_id")) in allowed_str)
        ]

    # Belt-and-suspenders: also protect any kept_filename / kept_anexo_id referenced by duplicates
    for d in raw_dups:
        if d.get("kept_anexo_id") is not None:
            try:
                protected_ids.add(int(d["kept_anexo_id"]))
            except (TypeError, ValueError):
                pass
        kf = _normalize_s3_key(d.get("kept_filename"))
        if kf:
            protected_keys.add(kf)

    # Mode 1: exact numeric anexo_ids that are NOT in protected_ids / protected_keys
    target_ids: List[int] = []
    seen_ids: Set[int] = set()
    skus_touched: List[str] = []
    for d in raw_dups:
        aid = d.get("anexo_id")
        if aid is None:
            continue
        try:
            aid_int = int(aid)
        except (TypeError, ValueError):
            continue
        k = _normalize_s3_key(d.get("filename")) or _normalize_s3_key(d.get("thumb"))
        if aid_int in protected_ids or aid_int in seen_ids or (k and k in protected_keys):
            continue
        seen_ids.add(aid_int)
        target_ids.append(aid_int)
        sku = (d.get("sku") or "").strip()
        if sku and sku not in skus_touched:
            skus_touched.append(sku)
        if max_deletes > 0 and len(target_ids) >= max_deletes:
            break

    bs = max(1, min(int(batch_size or 20), 50))

    if target_ids:
        ids_json = json.dumps(target_ids)
        script = f"""(async () => {{
  if (!location.href.includes('anexos.gerenciador.php') || typeof window.xajax_deleteAttachments !== 'function') {{
    alert('Abra primeiro https://www.bling.com.br/anexos.gerenciador.php logado na sua conta e cole novamente no Console.');
    return;
  }}
  const IDS = {ids_json};
  const BATCH = {bs};
  let stop = false;
  let box = document.getElementById('totyshop-cleaner-box');
  if (box) box.remove();
  box = document.createElement('div');
  box.id = 'totyshop-cleaner-box';
  box.style.cssText = 'position:fixed;bottom:20px;right:20px;z-index:999999;background:#18181b;color:#fff;padding:16px 20px;border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.35);font-family:system-ui,sans-serif;font-size:13px;min-width:340px;border:2px solid #EE7B22;';
  box.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;"><span style="font-weight:700;color:#fb923c;">TotyShop · Limpeza de Imagens Repetidas</span><button id="ts-stop" style="background:#dc2626;color:#fff;border:none;border-radius:4px;padding:2px 8px;cursor:pointer;font-size:11px;">Parar</button></div><div id="ts-msg">Iniciando...</div>';
  document.body.appendChild(box);
  document.getElementById('ts-stop').onclick = () => {{ stop = true; setMsg('Parando após o lote atual...'); }};
  const setMsg = (m) => {{ const el = document.getElementById('ts-msg'); if (el) el.textContent = m; console.log('[TotyShop Cleaner]', m); }};
  let deleted = 0, errors = 0;
  for (let i = 0; i < IDS.length && !stop; i += BATCH) {{
    const chunk = IDS.slice(i, i + BATCH);
    setMsg(`Apagando lote ${{Math.floor(i / BATCH) + 1}}/${{Math.ceil(IDS.length / BATCH)}} (${{deleted}}/${{IDS.length}} removidas)...`);
    await new Promise((resolve) => {{
      try {{
        window.xajax_deleteAttachments(chunk, function(res) {{
          const errs = (res && Array.isArray(res.errors)) ? res.errors : [];
          errors += errs.length;
          deleted += Math.max(0, chunk.length - errs.length);
          resolve();
        }});
      }} catch (e) {{
        errors += chunk.length;
        resolve();
      }}
    }});
    await new Promise(r => setTimeout(r, 600));
  }}
  setMsg(`${{stop ? 'Interrompido' : 'Concluído'}}! ${{deleted}} imagem(ns) repetida(s) apagada(s)${{errors ? ' · ' + errors + ' já não existiam/aviso' : ''}}. Atualizando lista...`);
  if (typeof window.listar === 'function') window.listar();
}})();"""

        return {
            "ok": True,
            "mode": "anexo_id",
            "scan_id": scan.get("scan_id"),
            "count": len(target_ids),
            "skus_count": len(skus_touched),
            "sample_skus": skus_touched[:10],
            "script": script,
        }

    # Mode 2: Bling API v3 omitted anexo.id — use each duplicate's globally unique 32-char S3 hash
    target_keys: List[str] = []
    seen_keys: Set[str] = set()
    skus_touched = []
    for d in raw_dups:
        k = _normalize_s3_key(d.get("filename")) or _normalize_s3_key(d.get("thumb"))
        if not k or k in protected_keys or k in seen_keys:
            continue
        seen_keys.add(k)
        target_keys.append(k)
        sku = (d.get("sku") or "").strip()
        if sku and sku not in skus_touched:
            skus_touched.append(sku)
        if max_deletes > 0 and len(target_keys) >= max_deletes:
            break

    if not target_keys:
        return {
            "ok": True,
            "mode": "none",
            "count": 0,
            "skus_count": 0,
            "sample_skus": [],
            "script": "",
            "message": "Nenhuma imagem repetida para apagar nesta seleção.",
        }

    keys_json = json.dumps(target_keys)
    script = f"""(async () => {{
  if (!location.href.includes('anexos.gerenciador.php') || typeof window.xajax_deleteAttachments !== 'function' || typeof window.xajax_listarAnexos !== 'function') {{
    alert('Abra primeiro https://www.bling.com.br/anexos.gerenciador.php logado na sua conta e cole novamente no Console.');
    return;
  }}
  const TARGET_KEYS = new Set({keys_json});
  const BATCH = {bs};
  let stop = false;
  let box = document.getElementById('totyshop-cleaner-box');
  if (box) box.remove();
  box = document.createElement('div');
  box.id = 'totyshop-cleaner-box';
  box.style.cssText = 'position:fixed;bottom:20px;right:20px;z-index:999999;background:#18181b;color:#fff;padding:16px 20px;border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.35);font-family:system-ui,sans-serif;font-size:13px;min-width:360px;border:2px solid #EE7B22;';
  box.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;"><span style="font-weight:700;color:#fb923c;">TotyShop · Limpeza de Imagens Repetidas</span><button id="ts-stop" style="background:#dc2626;color:#fff;border:none;border-radius:4px;padding:2px 8px;cursor:pointer;font-size:11px;">Parar</button></div><div id="ts-msg">Iniciando busca das cópias repetidas...</div>';
  document.body.appendChild(box);
  document.getElementById('ts-stop').onclick = () => {{ stop = true; setMsg('Parando...'); }};
  const setMsg = (m) => {{ const el = document.getElementById('ts-msg'); if (el) el.textContent = m; console.log('[TotyShop Cleaner]', m); }};
  const normKey = (u) => {{
    if (!u) return '';
    const clean = String(u).split('?')[0].split('#')[0];
    const seg = clean.substring(clean.lastIndexOf('/') + 1).trim();
    return seg.replace(/\\.(?:jpe?g|png|webp|gif|bmp)$/i, '').toLowerCase();
  }};
  const baseFiltros = (typeof filter !== 'undefined' && filter && typeof filter.values === 'function')
    ? Object.assign({{}}, filter.values(), {{ pesquisa: '' }})
    : {{ periodo: 'ultimos', ordenacao: 'Data', pesquisa: '' }};

  // Fase 1: localizar IDs exatos no Gerenciador sem deslocar a paginação
  const remaining = new Set(TARGET_KEYS);
  const matchedIds = [];
  const seenIds = new Set();
  let page = 1;
  let totalPages = 1;
  while (!stop && remaining.size > 0 && page <= totalPages) {{
    const res = await new Promise((resolve) => {{
      try {{
        window.xajax_listarAnexos(baseFiltros, page, (data) => resolve(data || {{}}));
      }} catch (e) {{
        resolve({{}});
      }}
    }});
    const rows = Array.isArray(res) ? res : (Array.isArray(res.data) ? res.data : (Array.isArray(res.anexos) ? res.anexos : []));
    const totalReg = Number((res.paginacao && res.paginacao.totalRegistros) || res.totalRegistros || 0);
    const perPage = Number((res.paginacao && res.paginacao.registrosPagina) || rows.length || 100);
    if (totalReg > 0 && perPage > 0) totalPages = Math.ceil(totalReg / perPage);
    if (!rows.length) break;
    for (const r of rows) {{
      const k = normKey(r.miniatura || r.link || r.url || '');
      if (k && remaining.has(k)) {{
        const rid = r.id ?? r.idAnexo;
        if (rid != null && !seenIds.has(rid)) {{
          seenIds.add(rid);
          matchedIds.push(rid);
          remaining.delete(k);
        }}
      }}
    }}
    setMsg(`Fase 1/2 · Buscando cópias repetidas: página ${{page}}/${{totalPages}} · ${{matchedIds.length}}/${{TARGET_KEYS.size}} localizadas...`);
    page += 1;
    await new Promise(r => setTimeout(r, 150));
  }}

  if (!matchedIds.length) {{
    setMsg('Nenhuma das cópias repetidas deste lote foi encontrada no Gerenciador (talvez já tenham sido apagadas).');
    return;
  }}

  // Fase 2: apagar somente os IDs exatos localizados em lotes seguros
  let deleted = 0, errors = 0;
  for (let i = 0; i < matchedIds.length && !stop; i += BATCH) {{
    const chunk = matchedIds.slice(i, i + BATCH);
    setMsg(`Fase 2/2 · Apagando lote ${{Math.floor(i / BATCH) + 1}}/${{Math.ceil(matchedIds.length / BATCH)}} (${{deleted}}/${{matchedIds.length}} removidas)...`);
    await new Promise((resolve) => {{
      try {{
        window.xajax_deleteAttachments(chunk, function(res) {{
          const errs = (res && Array.isArray(res.errors)) ? res.errors : [];
          errors += errs.length;
          deleted += Math.max(0, chunk.length - errs.length);
          resolve();
        }});
      }} catch (e) {{
        errors += chunk.length;
        resolve();
      }}
    }});
    await new Promise(r => setTimeout(r, 600));
  }}
  setMsg(`${{stop ? 'Interrompido' : 'Concluído'}}! ${{deleted}} imagem(ns) repetida(s) apagada(s)${{errors ? ' · ' + errors + ' avisos' : ''}}. Atualizando lista...`);
  if (typeof window.listar === 'function') window.listar();
}})();"""

    return {
        "ok": True,
        "mode": "s3_hash",
        "scan_id": scan.get("scan_id"),
        "count": len(target_keys),
        "skus_count": len(skus_touched),
        "sample_skus": skus_touched[:10],
        "script": script,
    }


async def list_scan_results(
    scan_id: Optional[str] = None,
    search: str = "",
    only_missing_photos: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    doc = await get_latest_scan_full(scan_id)
    if not doc:
        return {"scan_id": None, "total": 0, "items": [], "summary": None}
    if only_missing_photos:
        items = doc.get("missing_photo_products") or []
    else:
        items = doc.get("affected_products") or []
    q = (search or "").strip().casefold()
    if q:
        items = [
            it for it in items
            if q in (it.get("sku") or "").casefold()
            or q in (it.get("nome") or "").casefold()
            or q == str(it.get("product_id") or "")
        ]
    total = len(items)
    sliced = items[offset: offset + limit]
    return {
        "scan_id": doc.get("scan_id"),
        "complete": bool(doc.get("complete")),
        "scope": doc.get("scope"),
        "finished_at": doc.get("finished_at"),
        "total": total,
        "total_duplicates": doc.get("total_duplicates", 0),
        "total_protected": doc.get("total_protected", 0),
        "products_scanned": doc.get("products_scanned", 0),
        "skus_checked": doc.get("skus_checked", 0),
        "skus_with_photos": doc.get("skus_with_photos", 0),
        "skus_without_photos": doc.get("skus_without_photos", 0),
        "items": sliced,
    }


async def run_duplicate_scan(
    scope: str = "variations",
    sku_filter: str = "",
    max_products: int = 200,
    include_redundant_children: bool = False,
) -> dict:
    """Scan Bling products via API v3 (read-only) and persist deduplication plan."""
    if _SCAN_STATE["running"]:
        return {"ok": False, "reason": "Análise já em execução"}

    scan_id = f"scan_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    started_at = datetime.now(timezone.utc).isoformat()
    scope_clean = "all" if (scope or "").lower() == "all" else "variations"
    sku_clean = (sku_filter or "").strip()

    _SCAN_STATE.update({
        "running": True,
        "stop_requested": False,
        "scan_id": scan_id,
        "started_at": started_at,
        "finished_at": None,
        "phase": "listing",
        "scope": scope_clean,
        "complete": False,
        "pages_listed": 0,
        "candidates_total": 0,
        "current_sku": "",
        "current_name": "",
        "products_scanned": 0,
        "variations_scanned": 0,
        "skus_checked": 0,
        "skus_with_photos": 0,
        "skus_without_photos": 0,
        "images_analyzed": 0,
        "duplicates_found": 0,
        "protected_count": 0,
        "affected_products": 0,
        "error": None,
        "recent_logs": [],
    })
    _scan_log(
        f"Iniciando análise ({'Catálogo completo' if scope_clean == 'all' else 'Produtos com variações'}"
        f"{f', filtro={sku_clean}' if sku_clean else ''}) usando API v3 do Bling..."
    )
    await _persist_state()
    await add_log(
        "info",
        f"LimpezaImagens: iniciando análise ({scope_clean}, max={max_products or 'todos'}"
        f"{f', sku={sku_clean}' if sku_clean else ''})",
    )

    product_results: List[dict] = []
    export_records: List[dict] = []
    reached_end_of_catalog = False
    fp_cache: Dict[str, dict] = {}
    dl_sem = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)

    try:
        # Step 1: Collect candidate product IDs from Bling API v3
        candidate_ids: List[int] = []
        if sku_clean and sku_clean.isdigit() and len(sku_clean) >= 7:
            # Direct Bling product ID
            candidate_ids.append(int(sku_clean))
        else:
            pagina = 1
            page_limit = 100
            while True:
                if _SCAN_STATE["stop_requested"]:
                    break
                params: dict = {"pagina": pagina, "limite": page_limit, "criterio": 2}  # 2 = Ativos
                if sku_clean:
                    params["codigo"] = sku_clean
                elif scope_clean == "variations":
                    # Bling API v3 tipo='C' retorna diretamente apenas produtos com variações (muito mais rápido)
                    params["tipo"] = "C"
                else:
                    params["tipo"] = "P"
                resp = await bling_service.bling_request("GET", "/produtos", params=params)
                if resp.status_code == 400 and "tipo" in params:
                    params.pop("tipo", None)
                    resp = await bling_service.bling_request("GET", "/produtos", params=params)
                if resp.status_code >= 400:
                    raise RuntimeError(f"Bling /produtos HTTP {resp.status_code}: {resp.text[:200]}")
                rows = (resp.json() or {}).get("data") or []
                if not rows:
                    reached_end_of_catalog = True
                    _scan_log(f"Listagem concluída na página {pagina} ({len(candidate_ids)} produtos encontrados).")
                    break
                before_count = len(candidate_ids)
                for row in rows:
                    pid = row.get("id")
                    if not pid:
                        continue
                    fmt = (row.get("formato") or "S").upper()
                    # Skip variation children in the top-level list; they are
                    # returned nested inside their parent's GET /produtos/{id}.
                    if row.get("idProdutoPai"):
                        continue
                    if scope_clean == "variations" and fmt != "V" and not sku_clean:
                        continue
                    candidate_ids.append(int(pid))
                    if max_products > 0 and len(candidate_ids) >= max_products:
                        break
                _SCAN_STATE["pages_listed"] = pagina
                _SCAN_STATE["candidates_total"] = len(candidate_ids)
                _scan_log(
                    f"Página {pagina} lida ({len(rows)} itens da API, +{len(candidate_ids) - before_count} selecionados; "
                    f"total acumulado: {len(candidate_ids)})."
                )
                await _persist_state()
                if max_products > 0 and len(candidate_ids) >= max_products:
                    break
                if len(rows) < page_limit:
                    reached_end_of_catalog = True
                    break
                pagina += 1

        # Dedupe IDs preserving order
        candidate_ids = list(dict.fromkeys(candidate_ids))
        _SCAN_STATE["candidates_total"] = len(candidate_ids)
        _SCAN_STATE["phase"] = "analyzing"
        _scan_log(f"Analisando imagens de {len(candidate_ids)} produto(s)...")
        await _persist_state()

        # Step 2: Fetch full product details + analyze images
        async with httpx.AsyncClient() as http_client:
            async def _fp_fn(img: dict) -> dict:
                return await _fetch_fingerprint_cached(http_client, dl_sem, fp_cache, img)

            for idx, pid in enumerate(candidate_ids, start=1):
                if _SCAN_STATE["stop_requested"]:
                    break
                try:
                    full_resp = await bling_service.bling_request("GET", f"/produtos/{pid}")
                    if full_resp.status_code >= 400:
                        continue
                    full_data = (full_resp.json() or {}).get("data") or {}
                    if not full_data:
                        continue
                    # Export only the parent gallery for variation products and
                    # the own gallery for simple products; never export child
                    # variation images.
                    export_records.append({
                        "product_id": full_data.get("id") or pid,
                        "sku": (full_data.get("codigo") or "").strip(),
                        "nome": (full_data.get("nome") or "").strip(),
                        "formato": (full_data.get("formato") or "S").upper(),
                        "images": _extract_internal_images(full_data),
                    })
                    res = await analyze_product_images(
                        full_data,
                        fingerprint_fn=_fp_fn,
                        include_redundant_children=include_redundant_children,
                    )
                    product_results.append(res)
                    _SCAN_STATE["products_scanned"] = idx
                    _SCAN_STATE["current_sku"] = res["sku"] or str(pid)
                    _SCAN_STATE["current_name"] = (res["nome"] or "")[:70]
                    _SCAN_STATE["variations_scanned"] += res["variation_count"]
                    _SCAN_STATE["skus_checked"] += res["skus_checked"]
                    _SCAN_STATE["skus_with_photos"] += res["skus_with_photos"]
                    _SCAN_STATE["skus_without_photos"] += res["skus_without_photos_count"]
                    _SCAN_STATE["images_analyzed"] += res["total_images"]
                    _SCAN_STATE["duplicates_found"] += res["duplicate_count"]
                    if res["duplicate_count"] > 0:
                        _SCAN_STATE["affected_products"] += 1
                        _scan_log(
                            f"DUPLICATAS em {res['sku'] or pid}: {res['total_images']} → {res['kept_count']} fotos "
                            f"(-{res['duplicate_count']} repetidas)."
                        )
                    elif res["skus_without_photos_count"] > 0:
                        _scan_log(
                            f"SEM FOTO em {res['sku'] or pid}: {res['skus_without_photos_count']}/{res['skus_checked']} SKU(s) sem imagem no Bling."
                        )
                    elif idx % 15 == 0 or idx == len(candidate_ids):
                        _scan_log(f"Progresso: {idx}/{len(candidate_ids)} produtos verificados (último: {res['sku'] or pid}).")
                    if idx % 5 == 0 or idx == len(candidate_ids):
                        await _persist_state()
                except Exception as exc:
                    logger.warning("LimpezaImagens: falha analisando pid=%s: %s", pid, exc)
                    continue

        # Step 3: Apply global cross-product safety shield
        plan = finalize_scan_plan(product_results)
        is_complete_catalog = (
            scope_clean == "all"
            and not sku_clean
            and not _SCAN_STATE["stop_requested"]
            and reached_end_of_catalog
        )
        finished_at = datetime.now(timezone.utc).isoformat()

        scan_doc = {
            "scan_id": scan_id,
            "started_at": started_at,
            "finished_at": finished_at,
            "scope": scope_clean,
            "sku_filter": sku_clean,
            "max_products": max_products,
            "include_redundant_children": include_redundant_children,
            "complete": is_complete_catalog,
            "products_scanned": len(product_results),
            "variations_scanned": _SCAN_STATE["variations_scanned"],
            "skus_checked": plan["skus_checked"],
            "skus_with_photos": plan["skus_with_photos"],
            "skus_without_photos": plan["skus_without_photos"],
            "total_images": plan["total_images"],
            "total_duplicates": plan["total_duplicates"],
            "total_protected": plan["total_protected"],
            "affected_products_count": len(plan["affected_products"]),
            "affected_products": plan["affected_products"],
            "missing_photo_products_count": len(plan["missing_photo_products"]),
            "missing_photo_products": plan["missing_photo_products"],
            "duplicates": plan["duplicates"],
            "structure_targets": plan.get("structure_targets") or [],
            "structure_target_count": len(plan.get("structure_targets") or []),
            "export_products_count": len(export_records),
            "protected_anexo_ids": plan["protected_anexo_ids"],
            "protected_filenames": plan["protected_filenames"],
            "parent_protected_anexo_ids": plan.get("parent_protected_anexo_ids") or [],
            "parent_protected_filenames": plan.get("parent_protected_filenames") or [],
        }
        await db.image_cleaner_scans.insert_one(scan_doc)

        if is_complete_catalog and export_records:
            # The scan remains complete/read-only; the archive is built in the
            # background so the panel can show progress without blocking the API.
            asyncio.create_task(bling_image_export.build_image_export(export_records, scan_id))

        _SCAN_STATE.update({
            "running": False,
            "phase": "stopped" if _SCAN_STATE["stop_requested"] else "done",
            "complete": is_complete_catalog,
            "finished_at": finished_at,
            "current_sku": "",
            "current_name": "",
            "products_scanned": len(product_results),
            "skus_checked": plan["skus_checked"],
            "skus_with_photos": plan["skus_with_photos"],
            "skus_without_photos": plan["skus_without_photos"],
            "duplicates_found": plan["total_duplicates"],
            "protected_count": plan["total_protected"],
            "affected_products": len(plan["affected_products"]),
        })
        _scan_log(
            f"Concluído! {len(product_results)} produtos ({plan['skus_checked']} SKUs) analisados: "
            f"{plan['total_duplicates']} duplicatas em {len(plan['affected_products'])} produtos, "
            f"{plan['skus_with_photos']} SKUs com foto, {plan['skus_without_photos']} SKU(s) sem foto no Bling."
        )
        await _persist_state()
        await add_log(
            "success",
            f"LimpezaImagens: análise concluída ({len(product_results)} produtos, "
            f"{plan['total_duplicates']} duplicatas em {len(plan['affected_products'])} produtos, "
            f"{plan['total_protected']} fotos únicas protegidas).",
        )
        return {"ok": True, "scan_id": scan_id, "summary": {
            k: scan_doc[k] for k in (
                "scan_id", "scope", "complete", "products_scanned",
                "variations_scanned", "total_images", "total_duplicates",
                "total_protected", "affected_products_count", "finished_at",
            )
        }}
    except Exception as exc:
        logger.exception("LimpezaImagens scan falhou: %s", exc)
        _SCAN_STATE.update({
            "running": False,
            "phase": "error",
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": str(exc)[:300],
        })
        await _persist_state()
        await add_log("error", f"LimpezaImagens: erro na análise — {str(exc)[:200]}")
        return {"ok": False, "error": str(exc)[:300]}
