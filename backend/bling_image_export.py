"""Automatic export of Bling parent/simple product images.

The Railway container cannot write directly to a Windows D: drive.  This module
creates a durable ZIP under the configured exports directory; the panel exposes
it as a download so it can be saved into the user's Google Drive-synced folder.
Only parent galleries and simple-product galleries are exported. Variation
children are deliberately excluded.
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import unicodedata
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import httpx

from storage_paths import exports_dir

logger = logging.getLogger(__name__)

BANK_ROOT = "BANCO_DE_IMAGENS_BLING"

_EXPORT_STATE: dict = {
    "running": False,
    "phase": "idle",
    "export_id": None,
    "started_at": None,
    "finished_at": None,
    "total_products": 0,
    "processed_products": 0,
    "images_found": 0,
    "images_downloaded": 0,
    "images_failed": 0,
    "file_name": None,
    "file_size": 0,
    "error": None,
}


def _safe_name(value: str, fallback: str = "produto") -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._-")
    return text[:120] or fallback


def _image_filename(img: dict, index: int) -> str:
    raw = (img.get("filename") or "").strip()
    raw = _safe_name(raw, f"imagem_{index:02d}.jpg")
    if "." not in raw:
        raw += ".jpg"
    return raw


def _unique_images(images: List[dict]) -> List[dict]:
    seen = set()
    result = []
    for img in images or []:
        link = (img.get("link") or "").strip()
        if not link:
            continue
        key = (img.get("filename") or link.split("?", 1)[0].rsplit("/", 1)[-1]).casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append({**img, "link": link})
    return result


def get_export_state() -> dict:
    return dict(_EXPORT_STATE)


def latest_export_path() -> Optional[Path]:
    name = _EXPORT_STATE.get("file_name")
    if not name:
        return None
    path = exports_dir() / name
    return path if path.exists() else None


async def _download(client: httpx.AsyncClient, sem: asyncio.Semaphore, img: dict) -> bytes:
    async with sem:
        try:
            resp = await client.get(img["link"], timeout=30.0, follow_redirects=True)
            if resp.status_code < 400 and resp.content:
                return resp.content
        except Exception:
            pass
    return b""


async def build_image_export(records: List[dict], export_id: Optional[str] = None) -> dict:
    """Build a ZIP from records containing only parent/simple product galleries."""
    if _EXPORT_STATE["running"]:
        return {"ok": False, "reason": "Exportação já em andamento"}
    export_id = export_id or f"img_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    _EXPORT_STATE.update({
        "running": True,
        "phase": "downloading",
        "export_id": export_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "total_products": len(records or []),
        "processed_products": 0,
        "images_found": 0,
        "images_downloaded": 0,
        "images_failed": 0,
        "file_name": None,
        "file_size": 0,
        "error": None,
    })
    out_dir = exports_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    file_name = f"imagens_pais_e_produtos_simples_{export_id}.zip"
    final_path = out_dir / file_name
    tmp_path = out_dir / f".{file_name}.part"
    manifest_rows: List[dict] = []
    sem = asyncio.Semaphore(8)

    try:
        async with httpx.AsyncClient() as client:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for record in records or []:
                    fmt = (record.get("formato") or "S").upper()
                    sku = (record.get("sku") or f"produto_{record.get('product_id')}").strip()
                    category = "Produtos_Pai" if fmt == "V" else "Produtos_Simples"
                    folder = f"{BANK_ROOT}/{category}/{_safe_name(sku, str(record.get('product_id') or 'produto'))}"
                    images = _unique_images(record.get("images") or [])
                    _EXPORT_STATE["images_found"] += len(images)
                    for idx, img in enumerate(images, start=1):
                        filename = _image_filename(img, idx)
                        data = await _download(client, sem, img)
                        if data:
                            archive.writestr(f"{folder}/{idx:02d}_{filename}", data)
                            _EXPORT_STATE["images_downloaded"] += 1
                            result = "baixada"
                        else:
                            _EXPORT_STATE["images_failed"] += 1
                            result = "falhou"
                        manifest_rows.append({
                            "tipo": "produto_pai" if fmt == "V" else "produto_simples",
                            "sku": sku,
                            "produto_id": record.get("product_id") or "",
                            "nome": record.get("nome") or "",
                            "arquivo": f"{folder}/{idx:02d}_{filename}",
                            "url_bling": img.get("link") or "",
                            "resultado": result,
                        })
                    _EXPORT_STATE["processed_products"] += 1

                buffer = io.StringIO()
                writer = csv.DictWriter(buffer, fieldnames=[
                    "tipo", "sku", "produto_id", "nome", "arquivo", "url_bling", "resultado",
                ])
                writer.writeheader()
                writer.writerows(manifest_rows)
                archive.writestr(f"{BANK_ROOT}/INDICE_IMAGENS.csv", buffer.getvalue().encode("utf-8-sig"))
                archive.writestr(
                    f"{BANK_ROOT}/LEIA-ME.txt",
                    (
                        "Banco de Imagens Bling — imagens do produto pai e produtos simples.\n"
                        "Extraia esta pasta em D:\\Meu Drive\\Jonh\\BANCO DE IMAGENS BLING.\n"
                        "As imagens das variações NÃO foram incluídas.\n"
                        "Use o SKU para localizar cada pasta no Bling.\n"
                    ).encode("utf-8"),
                )
        tmp_path.replace(final_path)
        _EXPORT_STATE.update({
            "running": False,
            "phase": "done",
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "file_name": file_name,
            "file_size": final_path.stat().st_size,
        })
        return {"ok": True, "file_name": file_name, "count": len(manifest_rows)}
    except Exception as exc:
        logger.exception("image export failed")
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        _EXPORT_STATE.update({
            "running": False,
            "phase": "error",
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": str(exc)[:300],
        })
        return {"ok": False, "error": str(exc)[:300]}
