"""Optional AI inspection for product images.

Used as a cautious fallback: it may confirm visible colors/model variations and
brand marks, but it never overrides explicit text saying variations are random
or sent according to stock.
"""
from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import uuid
from typing import Optional

import httpx
from emergentintegrations.llm.chat import FileContentWithMimeType, LlmChat, UserMessage


LLM_PROVIDER = "openai"
LLM_MODEL = "gpt-5.4"


def _json_from_text(text: str) -> dict:
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text or "", re.DOTALL)
        if not m:
            return {}
        try:
            return json.loads(m.group(0))
        except Exception:
            return {}


def _norm_color(value: str) -> str:
    value = re.sub(r"[^A-Za-zÀ-ÿ\s-]", " ", value or "")
    value = re.sub(r"\s+", " ", value).strip()
    return " ".join(w.capitalize() for w in value.split())


async def _download_image(url: str) -> Optional[tuple[str, str]]:
    if not url or not url.startswith("http"):
        return None
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        resp = await client.get(url)
        if resp.status_code >= 400:
            return None
        ctype = (resp.headers.get("content-type") or "").split(";")[0].lower()
        if ctype not in {"image/jpeg", "image/png", "image/webp"}:
            return None
        suffix = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}[ctype]
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp.write(resp.content[:5_000_000])
        tmp.close()
        return tmp.name, ctype


async def inspect_product_images(title: str, description: str, image_urls: list[str], max_images: int = 3) -> dict:
    api_key = os.environ.get("EMERGENT_LLM_KEY")
    if not api_key or not image_urls:
        return {"ok": False, "reason": "no_key_or_images"}

    files = []
    for url in image_urls[:max_images]:
        try:
            downloaded = await _download_image(url)
            if downloaded:
                path, mime = downloaded
                files.append(FileContentWithMimeType(file_path=path, mime_type=mime))
        except Exception:
            continue
    if not files:
        return {"ok": False, "reason": "no_supported_images"}

    system = (
        "Você analisa fotos de produtos para cadastro em marketplaces. "
        "Responda SOMENTE JSON válido. Não invente cores, marca ou variações. "
        "Se a foto mostrar apenas embalagem, texto confuso ou não der para confirmar, use arrays vazios e confidence='low'."
    )
    prompt = {
        "titulo": title[:220],
        "descricao": (description or "")[:1200],
        "retorne_json": {
            "visible_colors": ["Preto", "Azul"],
            "visible_models": [],
            "brand": "marca visível ou vazia",
            "variation_allowed_from_image": True,
            "confidence": "high|medium|low",
            "notes": "curto"
        },
        "regras": [
            "visible_colors deve conter só cores realmente visíveis no produto.",
            "Não use cor de fundo, sombra ou embalagem como variação.",
            "Marca só se aparecer claramente na foto ou no texto fornecido.",
        ],
    }
    try:
        chat = LlmChat(
            api_key=api_key,
            session_id=f"product-image-{uuid.uuid4()}",
            system_message=system,
        ).with_model(LLM_PROVIDER, LLM_MODEL)
        raw = await chat.send_message(UserMessage(text=json.dumps(prompt, ensure_ascii=False), file_contents=files))
        data = _json_from_text(str(raw))
        colors = []
        for c in data.get("visible_colors") or []:
            nc = _norm_color(str(c))
            if nc and nc not in colors:
                colors.append(nc)
        return {
            "ok": True,
            "visible_colors": colors[:12],
            "visible_models": data.get("visible_models") or [],
            "brand": _norm_color(str(data.get("brand") or ""))[:80],
            "variation_allowed_from_image": bool(data.get("variation_allowed_from_image")),
            "confidence": data.get("confidence") if data.get("confidence") in {"high", "medium", "low"} else "low",
            "notes": str(data.get("notes") or "")[:240],
        }
    except Exception as e:
        return {"ok": False, "reason": str(e)[:160]}