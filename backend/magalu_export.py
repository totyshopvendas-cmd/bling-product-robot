"""Magazine Luiza spreadsheet generator.

Builds a Magalu-ready XLSX from Bling + persisted JohnDrop raw data. The
uploaded Magalu model is preserved as the template; data starts on the rows
expected by the workbook:
  - PRODUTO: row 5
  - ESTOQUE: row 4
  - PREÇO: row 4
"""
from __future__ import annotations

import json
import os
import re
import uuid
from copy import copy
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape
import zipfile
import xml.etree.ElementTree as ET

from emergentintegrations.llm.chat import LlmChat, UserMessage
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from openpyxl import load_workbook
from pydantic import BaseModel, Field

import bling_enrichment
import bling_service
from bling_variations import _variation_sigla
from db import db
from robot_service import add_log


router = APIRouter(prefix="/magalu", tags=["magalu"])

TEMPLATE_PATH = Path(__file__).parent / "templates" / "magalu_template.xlsx"
SHOPEE_TEMPLATE_PATH = Path(__file__).parent / "templates" / "shopee_template.xlsx"
AMAZON_TEMPLATE_PATH = Path(__file__).parent / "templates" / "amazon_template.xlsm"
LLM_PROVIDER = "anthropic"
LLM_MODEL = "claude-haiku-4-5-20251001"

PRODUCT_START_ROW = 5
STOCK_START_ROW = 4
PRICE_START_ROW = 4
MAX_PRODUCTS = 20


class MagaluGenerateRequest(BaseModel):
    marketplace: str = "magalu"
    limit: int = Field(default=5, ge=1, le=MAX_PRODUCTS)
    skus: list[str] = Field(default_factory=list)
    use_ai: bool = True
    include_variations: bool = True


def _clean_sku(s: str) -> str:
    return (s or "").strip()


def _strip_html(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.IGNORECASE)
    text = re.sub(r"</p>\s*<p>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _only_digits(value) -> str:
    return re.sub(r"\D+", "", str(value or ""))


def _valid_ean(value) -> str:
    digits = _only_digits(value)
    if 8 <= len(digits) <= 14 and not re.fullmatch(r"0+", digits):
        return digits
    return ""


def _valid_ncm(value) -> str:
    digits = _only_digits(value)
    return digits if len(digits) == 8 else ""


def _barcode_from_raw(raw_text: str) -> str:
    m = re.search(r"c[oó]digo\s+de\s+barras\s*:\s*([0-9\s.\-/]{8,20})", raw_text or "", re.IGNORECASE)
    return _valid_ean(m.group(1)) if m else ""


def _brand_from_raw(raw_text: str) -> str:
    m = re.search(r"^\s*marca\s*:\s*([^\n\r]+)", raw_text or "", re.IGNORECASE | re.MULTILINE)
    if not m:
        return ""
    brand = m.group(1).strip(" -:.;")
    return brand[:80]


def _clean_title_for_magalu(title: str, sku: str) -> str:
    title = re.sub(r"\s+", " ", title or "").strip()
    if sku:
        title = re.sub(rf"\s*[-–—]?\s*{re.escape(sku)}\s*$", "", title, flags=re.IGNORECASE).strip()
    return title[:100]


def _clean_description_for_magalu(text: str) -> str:
    text = re.sub(
        r"^\s*c[oó]digo\s+de\s+barras\s*:\s*[0-9\s.\-/]{8,20}\s*$",
        "",
        text or "",
        flags=re.IGNORECASE | re.MULTILINE,
    )
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _money(value) -> Optional[float]:
    try:
        v = float(value or 0)
        return round(v, 2) if v > 0 else None
    except Exception:
        return None


def _stock(product: dict) -> Optional[int]:
    estoque = product.get("estoque") or {}
    val = estoque.get("saldoVirtualTotal", estoque.get("saldoFisicoTotal"))
    try:
        return max(0, int(val)) if val is not None else None
    except Exception:
        return None


def _kg(product: dict) -> Optional[float]:
    for key in ("pesoBruto", "pesoLiquido"):
        try:
            v = float(product.get(key) or 0)
            if v > 0:
                return round(v, 3)
        except Exception:
            continue
    return None


def _meters(value) -> Optional[float]:
    try:
        v = float(value or 0)
    except Exception:
        return None
    if v <= 0:
        return None
    if v > 3:
        v = v / 100
    return round(v, 3)


def _cm_from_meters(value) -> Optional[float]:
    try:
        v = float(value or 0)
    except Exception:
        return None
    if v <= 0:
        return None
    return round(v * 100, 1)


def _dims(product: dict) -> dict:
    d = product.get("dimensoes") or {}
    return {
        "altura": _meters(d.get("altura")),
        "largura": _meters(d.get("largura")),
        "comprimento": _meters(d.get("profundidade") or d.get("comprimento")),
    }


def _parse_weight_from_text(text: str) -> Optional[float]:
    m = re.search(r"peso(?:\s+do\s+produto)?\s*:\s*(\d+(?:[,.]\d+)?)\s*(kg|g|gramas?)", text or "", re.IGNORECASE)
    if not m:
        return None
    value = float(m.group(1).replace(",", "."))
    unit = m.group(2).lower()
    return round(value / 1000, 3) if unit.startswith("g") else round(value, 3)


def _parse_dims_from_text(text: str) -> dict:
    pattern = r"L\s*:\s*(\d+(?:[,.]\d+)?)\s*x\s*C\s*:\s*(\d+(?:[,.]\d+)?)\s*x\s*A\s*:\s*(\d+(?:[,.]\d+)?)\s*cm"
    m = re.search(pattern, text or "", re.IGNORECASE)
    if not m:
        return {}
    largura = float(m.group(1).replace(",", "."))
    comprimento = float(m.group(2).replace(",", "."))
    altura = float(m.group(3).replace(",", "."))
    return {"largura": largura, "profundidade": comprimento, "altura": altura}


def _images(product: dict) -> list[str]:
    imgs = ((product.get("midia") or {}).get("imagens") or {})
    urls: list[str] = []
    for item in (imgs.get("internas") or []):
        link = item.get("link") or item.get("linkMiniatura")
        if link:
            urls.append(link)
    for item in (imgs.get("externas") or []):
        link = item.get("link") or item.get("linkMiniatura")
        if link:
            urls.append(link)
    seen = set()
    out = []
    for url in urls:
        if url not in seen:
            out.append(url)
            seen.add(url)
    return out[:6]


def _origin(product: dict) -> str:
    origem = ((product.get("tributacao") or {}).get("origem"))
    try:
        code = int(origem)
    except Exception:
        return "Nacional"
    return "Importado" if code in (1, 2, 6, 7) else "Nacional"


def _variation_value(product: dict) -> tuple[str, str]:
    raw = ((product.get("variacao") or {}).get("nome") or "").strip()
    if not raw:
        name = product.get("nome") or ""
        m = re.search(r"\b(Cor|Tamanho|Modelo|Medida|Voltagem|Sabor|Capacidade|Peso|Volume)\s*:\s*([^|;]+)$", name, re.IGNORECASE)
        if m:
            raw = f"{m.group(1)}:{m.group(2)}"
    if ":" in raw:
        attr, value = raw.split(":", 1)
        attr = attr.strip().capitalize()
        value = value.strip()
        if attr.lower() in {"cor", "tamanho", "modelo", "medida", "voltagem", "sabor", "capacidade", "peso", "volume"}:
            return attr, value
    return "PRODUTO SEM VARIAÇÃO", ""


def _norm(value: str) -> str:
    return "".join(c.lower() for c in (value or "").strip() if c.isalnum())


def _raw_text(sku: str, raw_doc: Optional[dict], product: dict) -> str:
    parts = [
        (raw_doc or {}).get("raw_title") or "",
        (raw_doc or {}).get("raw_description") or "",
        product.get("descricaoCurta") or "",
        product.get("descricaoComplementar") or "",
    ]
    return _strip_html("\n\n".join([p for p in parts if p]))


def _default_ficha(product: dict, raw_text: str) -> list[dict]:
    ficha: list[dict] = []
    nome = product.get("nome") or ""
    marca = (product.get("marca") or "Generico").strip() or "Generico"
    if marca:
        ficha.append({"atributo": "Fabricante", "valor": marca})
    material_match = re.search(r"\b(aço inox|inox|plástico|plastico|silicone|alumínio|aluminio|vidro|metal|abs)\b", raw_text, re.IGNORECASE)
    if material_match:
        ficha.append({"atributo": "Material", "valor": material_match.group(1).title().replace("Plastico", "Plástico")})
    cap_match = re.search(r"\b(\d+(?:[,.]\d+)?)\s*(ml|l|litros?|gb|mah|w)\b", raw_text, re.IGNORECASE)
    if cap_match:
        ficha.append({"atributo": "Capacidade", "valor": f"{cap_match.group(1).replace('.', ',')} {cap_match.group(2)}"})
    model_match = re.search(r"\b[A-Z]{1,5}[- ]?\d{2,5}[A-Z0-9-]*\b", nome)
    if model_match:
        ficha.append({"atributo": "Referência", "valor": model_match.group(0)})
    return ficha[:9]


def _regulatory_defaults(text: str) -> tuple[dict, list[str]]:
    low = text.lower()
    warnings = []
    maybe_anatel = any(k in low for k in ["bluetooth", "wi-fi", "wifi", "wireless", "sem fio", "rádio", "radio"])
    if maybe_anatel:
        warnings.append("Possível exigência de ANATEL — certificado não foi inventado")
    return {
        "anatel": "" if maybe_anatel else "Não se Aplica",
        "anvisa": "Não se Aplica",
        "mapa": "Não se Aplica",
    }, warnings


async def _ai_enhance(product: dict, raw_text: str) -> dict:
    api_key = os.environ.get("EMERGENT_LLM_KEY")
    if not api_key or len(raw_text) < 40:
        return {}
    system = (
        "Você preenche dados comerciais para uma planilha de cadastro do marketplace Magazine Luiza. "
        "Responda SOMENTE JSON válido. Não invente EAN, NCM, ISBN, ANATEL, ANVISA ou MAPA. "
        "Use linguagem objetiva, sem HTML. TIPO_DE_PRODUTO só pode ser 'Não perecível' ou 'Perecível'. "
        "A ficha técnica deve ter no máximo 9 pares atributo/valor e usar apenas informações presentes ou inferências seguras."
    )
    prompt = {
        "produto": {
            "sku": product.get("codigo"),
            "nome": product.get("nome"),
            "marca": product.get("marca"),
            "preco": product.get("preco"),
            "peso": product.get("pesoBruto") or product.get("pesoLiquido"),
            "dimensoes": product.get("dimensoes"),
        },
        "texto_origem": raw_text[:5000],
        "saida_obrigatoria": {
            "titulo": "30 a 100 caracteres, sem exagero e sem marca proibida",
            "descricao": "descrição limpa e completa para consumidor final",
            "marca": "marca se existir; senão Generico",
            "tipo_produto": "Não perecível ou Perecível",
            "ficha": [{"atributo": "Material", "valor": "Aço inox"}],
            "avisos": ["campo que ficou inseguro"],
        },
    }
    try:
        chat = LlmChat(
            api_key=api_key,
            session_id=f"magalu-{uuid.uuid4()}",
            system_message=system,
        ).with_model(LLM_PROVIDER, LLM_MODEL)
        raw = await chat.send_message(UserMessage(text=json.dumps(prompt, ensure_ascii=False)))
        text = str(raw).strip()
        m = re.search(r"\{.*\}", text, re.DOTALL)
        return json.loads(m.group(0) if m else text)
    except Exception as e:
        await add_log("warning", f"Magalu IA: falhou para {product.get('codigo')}: {str(e)[:120]}")
        return {"avisos": ["IA indisponível; usado preenchimento automático básico"]}


async def _find_full_by_sku(sku: str) -> Optional[dict]:
    try:
        resp = await bling_service.bling_request("GET", "/produtos", params={"codigo": sku, "limite": 10})
    except Exception:
        return None
    if resp.status_code >= 400:
        return None
    items = (resp.json() or {}).get("data") or []
    target = next((it for it in items if (it.get("codigo") or "").strip().upper() == sku.upper()), None)
    if not target:
        return None
    return await bling_enrichment._fetch_bling_product_full(target.get("id"))


async def _fallback_product_from_raw(sku: str) -> Optional[dict]:
    raw = await db.product_raw.find_one({"sku": sku}, {"_id": 0})
    cache = await db.bling_enriched_cache.find_one({"sku": sku}, {"_id": 0})
    if not raw and not cache:
        return None
    text = "\n".join([str((raw or {}).get("raw_description") or ""), str((cache or {}).get("descricao_curta") or "")])
    images = (raw or {}).get("images") or []
    if (cache or {}).get("image_url"):
        images = [cache.get("image_url")] + images
    return {
        "id": (cache or {}).get("product_id"),
        "codigo": sku,
        "nome": (cache or {}).get("nome") or (raw or {}).get("raw_title") or sku,
        "marca": (cache or {}).get("marca") or _brand_from_raw(text),
        "preco": (cache or {}).get("preco") or (raw or {}).get("price"),
        "gtin": _barcode_from_raw(text),
        "descricaoCurta": (cache or {}).get("descricao_curta") or "",
        "descricaoComplementar": (raw or {}).get("raw_description") or "",
        "pesoBruto": _parse_weight_from_text(text),
        "pesoLiquido": _parse_weight_from_text(text),
        "dimensoes": _parse_dims_from_text(text),
        "midia": {"imagens": {"externas": [{"link": img} for img in images if img]}},
        "estoque": {"saldoVirtualTotal": (raw or {}).get("stock")},
        "tributacao": {},
        "variacoes": [],
    }


async def _recent_skus(limit: int) -> list[str]:
    out: list[str] = []
    async for doc in db.product_raw.find({}, {"_id": 0, "sku": 1}).sort("updated_at", -1).limit(limit * 3):
        sku = _clean_sku(doc.get("sku"))
        if sku and sku not in out:
            out.append(sku)
        if len(out) >= limit:
            return out
    async for doc in db.bling_enriched_cache.find({}, {"_id": 0, "sku": 1}).sort("enriched_at", -1).limit(limit * 3):
        sku = _clean_sku(doc.get("sku"))
        if sku and sku not in out:
            out.append(sku)
        if len(out) >= limit:
            return out
    return out


async def _collect_products(req: MagaluGenerateRequest) -> list[dict]:
    skus = [_clean_sku(s) for s in req.skus if _clean_sku(s)]
    if not skus:
        skus = await _recent_skus(req.limit)
    else:
        skus = skus[: req.limit]
    products: list[dict] = []
    for sku in skus:
        full = await _find_full_by_sku(sku)
        if not full:
            full = await _fallback_product_from_raw(sku)
        if full:
            products.append(full)
    return products


def _warning_missing(row: dict) -> list[str]:
    warnings = []
    for key, label in [
        ("TITULO_PRODUTO", "título"),
        ("DESCRICAO_ITEM", "descrição"),
        ("MARCA / Editora", "marca"),
        ("PESO", "peso"),
        ("ALTURA", "altura"),
        ("LARGURA", "largura"),
        ("COMPRIMENTO", "comprimento"),
        ("IMAGEM_1", "imagem principal"),
        ("PREÇO POR", "preço"),
    ]:
        if row.get(key) in (None, ""):
            warnings.append(f"Falta {label}")
    return warnings


async def _build_parent_rows(product: dict, group_code: int, use_ai: bool, include_variations: bool) -> dict:
    sku = _clean_sku(product.get("codigo"))
    raw_doc = await db.product_raw.find_one({"sku": sku}, {"_id": 0}) if sku else None
    raw_text = _raw_text(sku, raw_doc, product)
    ai = await _ai_enhance(product, raw_text) if use_ai else {}
    reg, reg_warnings = _regulatory_defaults(raw_text + "\n" + (product.get("nome") or ""))
    dims = _dims(product)
    images = _images(product)
    tributacao = product.get("tributacao") or {}
    title = _clean_title_for_magalu(ai.get("titulo") or product.get("nome") or sku, sku)
    description = ai.get("descricao") or _clean_description_for_magalu(raw_text) or product.get("nome") or sku
    marca = (ai.get("marca") or _brand_from_raw(raw_text) or product.get("marca") or "Generico").strip() or "Generico"
    tipo_produto = ai.get("tipo_produto") if ai.get("tipo_produto") in ("Não perecível", "Perecível") else "Não perecível"
    ficha = ai.get("ficha") if isinstance(ai.get("ficha"), list) else []
    ficha = [f for f in ficha if isinstance(f, dict) and f.get("atributo") and f.get("valor")]
    if not ficha:
        ficha = _default_ficha(product, raw_text)

    base = {
        "CÓDIGO PARA AGRUPAMENTO": group_code,
        "PARENT_SKU": sku,
        "SKU": sku,
        "EAN": _valid_ean(product.get("gtin") or product.get("gtinEmbalagem")) or _barcode_from_raw(raw_text),
        "NCM": _valid_ncm(tributacao.get("ncm")),
        "SUBSTITUICAO_TRIBUTARIA": "Não",
        "TITULO_PRODUTO": title,
        "DESCRICAO_ITEM": description[:4000],
        "MARCA / Editora": marca[:80],
        "ISBN": "",
        "ORIGEM_DO_PRODUTO": _origin(product),
        "PESO": _kg(product),
        "ALTURA": dims["altura"],
        "LARGURA": dims["largura"],
        "COMPRIMENTO": dims["comprimento"],
        "TIPO_DE_PRODUTO": tipo_produto,
        "Certificado de homologação da ANATEL": reg["anatel"],
        "Registro do produto ANVISA": reg["anvisa"],
        "Registro do produto Ministério da Agricultura (MAPA)": reg["mapa"],
        "ORIGEM_CODIGO": ((product.get("tributacao") or {}).get("origem")),
        "CEST": (tributacao.get("cest") or ""),
    }
    for i, url in enumerate(images, start=1):
        base[f"IMAGEM_{i}"] = url
    for i, spec in enumerate(ficha[:9], start=1):
        base[f"Atributo_ficha_{i}"] = str(spec.get("atributo"))[:60]
        base[f"Valor_ficha_{i}"] = str(spec.get("valor"))[:120]

    warnings = list(ai.get("avisos") or []) if isinstance(ai.get("avisos"), list) else []
    from robot_variations import build_variation_plan
    variation_plan = build_variation_plan(raw_text, product.get("nome") or "")
    entries = variation_plan["entries"] if variation_plan["status"] == "ready" else []
    raw_variations = [entry["value"] for entry in entries]
    raw_quantities = {e["value"]: e["stock"] for e in entries if e["stock"] is not None}
    raw_axes = {e["value"]: e["axis"] for e in entries}
    if variation_plan["status"] == "review":
        warnings.append(variation_plan["reason"])
    children = product.get("variacoes") or []
    rows = []
    if include_variations and children:
        child_by_value: dict[str, dict] = {}
        for child in children:
            _, child_value = _variation_value(child)
            if child_value:
                child_by_value[_norm(child_value)] = child

        ordered_children: list[tuple[Optional[dict], str]] = []
        used_child_ids = set()
        for raw_name in raw_variations:
            child = child_by_value.get(_norm(raw_name))
            if child:
                ordered_children.append((child, raw_name))
            else:
                warnings.append(f"Opção {raw_name} existe na descrição, mas não tem filho confirmado no Bling; linha não inventada")
            if child and child.get("id"):
                used_child_ids.add(child.get("id"))
        for child in children:
            if child.get("id") not in used_child_ids:
                _, child_value = _variation_value(child)
                ordered_children.append((child, child_value or child.get("nome") or "Variação"))

        for child, raw_name in ordered_children:
            row = dict(base)
            if child:
                attr, value = _variation_value(child)
                row["SKU"] = _clean_sku(child.get("codigo")) or f"{sku}-{child.get('id')}"
                row["PREÇO POR"] = _money(child.get("preco") or product.get("preco"))
                row["ESTOQUE"] = _stock(child)
                row["STOCK_CONFIRMED"] = row["ESTOQUE"] is not None
                row["ROW_SOURCE"] = "bling_child"
            else:
                attr, value = raw_axes.get(raw_name, "Cor"), raw_name
                row["SKU"] = f"{sku}-{_variation_sigla(raw_name)}"
                row["PREÇO POR"] = _money(product.get("preco"))
                row["ESTOQUE"] = raw_quantities.get(raw_name)
                row["STOCK_CONFIRMED"] = False
                row["ROW_SOURCE"] = "supplier_description"
                warnings.append(f"Variação {raw_name} está na JohnDrop, mas não apareceu como filha no Bling")
            row["Atributo_variacao_1"] = attr
            row["Valor_variacao_1"] = value
            rows.append(row)
    elif include_variations and raw_variations:
        for raw_name in raw_variations:
            row = dict(base)
            row["SKU"] = f"{sku}-{_variation_sigla(raw_name)}"
            row["PREÇO POR"] = _money(product.get("preco"))
            row["ESTOQUE"] = raw_quantities.get(raw_name)
            row["STOCK_CONFIRMED"] = False
            row["ROW_SOURCE"] = "supplier_description"
            row["Atributo_variacao_1"] = raw_axes[raw_name]
            row["Valor_variacao_1"] = raw_name
            rows.append(row)
        warnings.append("Variações montadas pela descrição JohnDrop porque o Bling não trouxe filhos")
    else:
        row = dict(base)
        row["PREÇO POR"] = _money(product.get("preco"))
        row["ESTOQUE"] = _stock(product)
        row["STOCK_CONFIRMED"] = row["ESTOQUE"] is not None
        row["ROW_SOURCE"] = "bling_product"
        row["Atributo_variacao_1"] = "PRODUTO SEM VARIAÇÃO"
        row["Valor_variacao_1"] = ""
        rows.append(row)

    warnings.extend(reg_warnings)
    for row in rows:
        warnings.extend(_warning_missing(row))
    warnings = sorted({str(w) for w in warnings if w})
    return {"sku": sku, "product_id": product.get("id"), "rows": rows, "warnings": warnings}


async def build_preview(req: MagaluGenerateRequest) -> dict:
    req.marketplace = (req.marketplace or "magalu").lower()
    if req.marketplace not in ("magalu", "shopee", "amazon"):
        raise HTTPException(400, "marketplace inválido")
    products = await _collect_products(req)
    groups = []
    all_rows = []
    for idx, product in enumerate(products, start=1):
        group = await _build_parent_rows(product, idx, req.use_ai, req.include_variations)
        groups.append({
            "sku": group["sku"],
            "product_id": group["product_id"],
            "rows_count": len(group["rows"]),
            "warnings": _marketplace_warnings(req.marketplace, group["warnings"], group["rows"]),
        })
        all_rows.extend(group["rows"])
    return {
        "ok": True,
        "marketplace": req.marketplace,
        "products": len(products),
        "rows": len(all_rows),
        "groups": groups,
        "preview_rows": all_rows[:50],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def _marketplace_warnings(marketplace: str, base_warnings: list[str], rows: list[dict]) -> list[str]:
    warnings = list(base_warnings or [])
    if marketplace == "shopee":
        warnings.append("Categoria Shopee exige ID oficial — não foi inventado automaticamente")
        warnings.append("Campos fiscais Shopee usam padrão conservador; confira com contador se necessário")
    if marketplace == "amazon":
        warnings.append("Modelo Amazon enviado é de ofertas; não cria produto novo no catálogo sem ASIN/EAN reconhecido")
        if any(not r.get("EAN") for r in rows):
            warnings.append("Amazon pode exigir EAN/GTIN ou ASIN para alguns SKUs")
    return sorted({str(w) for w in warnings if w})


def _headers(ws, row: int) -> dict[str, int]:
    out = {}
    for c in range(1, ws.max_column + 1):
        value = ws.cell(row, c).value
        if value:
            out[str(value).strip()] = c
    return out


def _copy_row_style(ws, source_row: int, target_row: int, max_col: int) -> None:
    if source_row == target_row:
        return
    for col in range(1, max_col + 1):
        src = ws.cell(source_row, col)
        dst = ws.cell(target_row, col)
        if src.has_style:
            dst._style = copy(src._style)
        if src.number_format:
            dst.number_format = src.number_format
        if src.alignment:
            dst.alignment = copy(src.alignment)
        if src.protection:
            dst.protection = copy(src.protection)
        if src.fill:
            dst.fill = copy(src.fill)
        if src.border:
            dst.border = copy(src.border)


def _write_product_sheet(ws, rows: list[dict]) -> None:
    headers = _headers(ws, 3)
    for r in range(PRODUCT_START_ROW, ws.max_row + 1):
        for c in range(1, ws.max_column + 1):
            ws.cell(r, c).value = None
    for offset, row in enumerate(rows):
        excel_row = PRODUCT_START_ROW + offset
        _copy_row_style(ws, PRODUCT_START_ROW, excel_row, ws.max_column)
        for key, value in row.items():
            if key in headers and key not in ("PREÇO DE", "PREÇO POR", "ESTOQUE"):
                ws.cell(excel_row, headers[key]).value = value


def _write_stock_sheet(ws, rows: list[dict]) -> None:
    for r in range(STOCK_START_ROW, ws.max_row + 1):
        for c in range(1, ws.max_column + 1):
            ws.cell(r, c).value = None
    for offset, row in enumerate(rows):
        excel_row = STOCK_START_ROW + offset
        _copy_row_style(ws, STOCK_START_ROW, excel_row, ws.max_column)
        ws.cell(excel_row, 1).value = "Não aplicável"
        ws.cell(excel_row, 2).value = "Magalu"
        ws.cell(excel_row, 3).value = row.get("SKU")
        ws.cell(excel_row, 4).value = row.get("ESTOQUE")


def _write_price_sheet(ws, rows: list[dict]) -> None:
    for r in range(PRICE_START_ROW, ws.max_row + 1):
        for c in range(1, ws.max_column + 1):
            ws.cell(r, c).value = None
    for offset, row in enumerate(rows):
        excel_row = PRICE_START_ROW + offset
        _copy_row_style(ws, PRICE_START_ROW, excel_row, ws.max_column)
        ws.cell(excel_row, 1).value = "Magalu"
        ws.cell(excel_row, 2).value = row.get("SKU")
        ws.cell(excel_row, 3).value = row.get("PREÇO DE") or None
        ws.cell(excel_row, 4).value = row.get("PREÇO POR")


async def build_workbook(req: MagaluGenerateRequest) -> tuple[bytes, dict]:
    preview = await build_preview(req)
    rows = preview["preview_rows"]
    if req.marketplace == "shopee":
        data = _build_shopee_workbook(rows)
        await add_log("success", f"Planilha Shopee gerada: {preview['products']} produtos, {preview['rows']} linhas")
        return data, preview
    if req.marketplace == "amazon":
        data = _build_amazon_workbook(rows)
        await add_log("success", f"Planilha Amazon gerada: {preview['products']} produtos, {preview['rows']} linhas")
        return data, preview
    if not TEMPLATE_PATH.exists():
        raise HTTPException(500, "Template Magalu não encontrado no servidor")
    wb = load_workbook(TEMPLATE_PATH)
    _write_product_sheet(wb["PRODUTO"], rows)
    _write_stock_sheet(wb["ESTOQUE"], rows)
    _write_price_sheet(wb["PREÇO"], rows)
    stream = BytesIO()
    wb.save(stream)
    await add_log("success", f"Planilha Magalu gerada: {preview['products']} produtos, {preview['rows']} linhas")
    return stream.getvalue(), preview


def _marketplace_filename(marketplace: str, products: int) -> str:
    label = {"magalu": "magalu", "shopee": "shopee", "amazon": "amazon"}.get(marketplace, "marketplace")
    ext = "xlsm" if marketplace == "amazon" else "xlsx"
    return f"{label}_produtos_{products}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"


def _shopee_tax_origin(row: dict) -> str:
    return "1 - Estrangeira: Importação direta, exceto a indicada no código 6" if row.get("ORIGEM_DO_PRODUTO") == "Importado" else "0 - Nacional, exceto as indicadas nos códigos 3, 4, 5 e 8"


def _row_images(row: dict) -> list[str]:
    return [row.get(f"IMAGEM_{i}") for i in range(1, 9) if row.get(f"IMAGEM_{i}")]


def _shopee_rows(rows: list[dict]) -> list[list]:
    out = []
    for row in rows:
        imgs = _row_images(row)
        has_var = row.get("Atributo_variacao_1") and row.get("Atributo_variacao_1") != "PRODUTO SEM VARIAÇÃO"
        vals = [None] * 53
        vals[0] = ""  # categoria oficial Shopee: revisar
        vals[1] = row.get("TITULO_PRODUTO")
        vals[2] = row.get("DESCRICAO_ITEM")
        vals[3] = row.get("PARENT_SKU") or row.get("SKU")
        if has_var:
            vals[4] = row.get("CÓDIGO PARA AGRUPAMENTO")
            vals[5] = row.get("Atributo_variacao_1")
            vals[6] = row.get("Valor_variacao_1")
            vals[7] = imgs[0] if imgs else ""
        vals[10] = row.get("PREÇO POR")
        vals[11] = row.get("ESTOQUE")
        vals[12] = row.get("SKU")
        vals[15] = row.get("EAN")
        for i, img in enumerate(imgs[:9]):
            vals[17 + i] = img
        vals[26] = row.get("PESO") or 0.1
        vals[27] = _cm_from_meters(row.get("COMPRIMENTO")) or 10
        vals[28] = _cm_from_meters(row.get("LARGURA")) or 10
        vals[29] = _cm_from_meters(row.get("ALTURA")) or 10
        vals[30] = "Desativado"
        vals[31] = "Ligado"
        vals[32] = "Desativado"
        vals[34] = row.get("NCM")
        vals[35] = "5102"
        vals[36] = "6102"
        vals[37] = _shopee_tax_origin(row)
        vals[38] = "102 - Tributada pelo Simples Nacional sem permissão de crédito"
        vals[39] = row.get("CEST") or ""
        vals[40] = "UNID (UNIDADE)"
        vals[41] = "01 - Operação Tributável com Alíquota Básica"
        vals[42] = 0
        vals[43] = "Venda de mercadoria"
        vals[44] = "0"
        vals[48] = "Não"
        out.append(vals)
    return out


def _read_shopee_sheet_path(z: zipfile.ZipFile) -> str:
    ns = {
        "a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    }
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    relmap = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
    for sheet in wb.findall(".//a:sheet", ns):
        if sheet.attrib.get("name") == "Modelo":
            rid = sheet.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            target = relmap[rid]
            return "xl/" + target if not target.startswith("/") else target[1:]
    raise HTTPException(500, "Aba Modelo não encontrada no template Shopee")


def _col_letter(n: int) -> str:
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _xml_cell(row_idx: int, col_idx: int, value) -> str:
    if value is None:
        return ""
    coord = f"{_col_letter(col_idx)}{row_idx}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{coord}"><v>{value}</v></c>'
    text = escape(str(value), {'"': '&quot;'})
    return f'<c r="{coord}" t="inlineStr"><is><t>{text}</t></is></c>'


def _build_shopee_sheet_xml(original: bytes, rows: list[list]) -> bytes:
    text = original.decode("utf-8")
    m = re.search(r"<sheetData>(.*?)</sheetData>", text, re.DOTALL)
    if not m:
        raise HTTPException(500, "sheetData Shopee não encontrado")
    body = m.group(1)
    kept = re.findall(r"<row[^>]* r=\"(?:[1-6])\".*?</row>", body, flags=re.DOTALL)
    new_rows = []
    for offset, values in enumerate(rows, start=7):
        cells = "".join(_xml_cell(offset, i + 1, v) for i, v in enumerate(values))
        new_rows.append(f'<row r="{offset}" spans="1:53">{cells}</row>')
    new_body = "".join(kept + new_rows)
    text = text[:m.start(1)] + new_body + text[m.end(1):]
    text = re.sub(r'<dimension ref="[^"]+"/>', f'<dimension ref="A1:BA{max(7, 6 + len(rows))}"/>', text)
    return text.encode("utf-8")


def _build_shopee_workbook(rows: list[dict]) -> bytes:
    if not SHOPEE_TEMPLATE_PATH.exists():
        raise HTTPException(500, "Template Shopee não encontrado no servidor")
    mapped = _shopee_rows(rows)
    out = BytesIO()
    with zipfile.ZipFile(SHOPEE_TEMPLATE_PATH, "r") as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        sheet_path = _read_shopee_sheet_path(zin)
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == sheet_path:
                data = _build_shopee_sheet_xml(data, mapped)
            if item.filename.startswith("xl/worksheets/") and item.filename.endswith(".xml"):
                pane_names = {b"bottom_left": b"bottomLeft", b"bottom_right": b"bottomRight", b"top_left": b"topLeft", b"top_right": b"topRight"}
                data = re.sub(rb'(activePane|pane)="(bottom_left|bottom_right|top_left|top_right)"',
                              lambda match: match.group(1) + b'="' + pane_names[match.group(2)] + b'"', data)
            zout.writestr(item, data)
    return out.getvalue()


def _amazon_rows(rows: list[dict]) -> list[list]:
    out = []
    for row in rows:
        imgs = _row_images(row)
        vals = [None] * 134
        vals[0] = row.get("SKU")
        vals[1] = "Criar ou editar"
        if row.get("EAN"):
            vals[2] = "EAN"
            vals[3] = row.get("EAN")
        vals[7] = row.get("PESO") or 0.1
        vals[8] = "Quilogramas"
        vals[9] = "Não"
        vals[10] = "Novo"
        for i, img in enumerate(imgs[:6]):
            vals[16 + i] = img
        vals[22] = row.get("NCM")
        vals[23] = "0"
        vals[24] = 1 if row.get("ORIGEM_DO_PRODUTO") == "Importado" else 0
        vals[25] = "Distribuidor"
        vals[26] = "ICMS"
        vals[27] = "102 -  Tributada pelo Simples Nacional sem permissão de crédito"
        vals[30] = "CEST" if row.get("CEST") else None
        vals[31] = row.get("CEST") or None
        vals[45] = "Logística do vendedor (Padrão)"
        vals[46] = row.get("ESTOQUE")
        vals[47] = 2
        vals[49] = "Desativado"
        vals[50] = row.get("PREÇO POR")
        vals[75] = "Modelo padrão da Amazon"
        vals[76] = _cm_from_meters(row.get("COMPRIMENTO")) or 10
        vals[77] = "Centímetros"
        vals[78] = _cm_from_meters(row.get("LARGURA")) or 10
        vals[79] = "Centímetros"
        vals[80] = _cm_from_meters(row.get("ALTURA")) or 10
        vals[81] = "Centímetros"
        vals[82] = vals[76]
        vals[83] = "Centímetros"
        vals[84] = vals[78]
        vals[85] = "Centímetros"
        vals[86] = vals[80]
        vals[87] = "Centímetros"
        vals[88] = row.get("PESO") or 0.1
        vals[89] = "Quilogramas"
        vals[90] = "Brasil" if row.get("ORIGEM_DO_PRODUTO") == "Nacional" else None
        vals[91] = "Não"
        vals[92] = "Não"
        vals[127] = "Não"
        vals[128] = "Não"
        out.append(vals)
    return out


def _build_amazon_workbook(rows: list[dict]) -> bytes:
    if not AMAZON_TEMPLATE_PATH.exists():
        raise HTTPException(500, "Template Amazon não encontrado no servidor")
    wb = load_workbook(AMAZON_TEMPLATE_PATH, keep_vba=True)
    ws = wb["Modelo"]
    for r in range(7, max(ws.max_row, 500) + 1):
        for c in range(1, ws.max_column + 1):
            ws.cell(r, c).value = None
    for ridx, values in enumerate(_amazon_rows(rows), start=7):
        _copy_row_style(ws, 6, ridx, ws.max_column)
        for cidx, value in enumerate(values, start=1):
            ws.cell(ridx, cidx).value = value
    stream = BytesIO()
    wb.save(stream)
    return stream.getvalue()


@router.post("/preview")
async def magalu_preview(req: MagaluGenerateRequest) -> dict:
    try:
        return await build_preview(req)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Falha ao montar prévia Magalu: {str(e)[:200]}")


@router.post("/export")
async def magalu_export(req: MagaluGenerateRequest):
    try:
        data, preview = await build_workbook(req)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Falha ao gerar planilha Magalu: {str(e)[:200]}")
    filename = _marketplace_filename(req.marketplace, preview["products"])
    return StreamingResponse(
        BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )