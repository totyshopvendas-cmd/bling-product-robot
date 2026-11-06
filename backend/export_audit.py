"""Read-only list/detail/spreadsheet audit. No fiscal corrections or AI calls."""
from datetime import datetime, timezone
from typing import Literal
from functools import lru_cache

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import bling_service
import magalu_export as exporter

router = APIRouter(prefix="/export-audit", tags=["export-audit"])

FIELDS = [
    ("SKU", "codigo", "SKU"), ("Título", "nome", "TITULO_PRODUTO"),
    ("Marca", "marca", "MARCA / Editora"), ("EAN", "gtin", "EAN"),
    ("NCM", "tributacao.ncm", "NCM"), ("Origem fiscal", "tributacao.origem", "ORIGEM_CODIGO"),
    ("CEST", "tributacao.cest", "CEST"), ("Categoria", "categoria.id", None),
    ("Peso bruto (kg)", "pesoBruto", "PESO"), ("Altura", "dimensoes.altura", "ALTURA"),
    ("Largura", "dimensoes.largura", "LARGURA"), ("Profundidade", "dimensoes.profundidade", "COMPRIMENTO"),
    ("Preço", "preco", "PREÇO POR"), ("Estoque", "estoque.saldoVirtualTotal", "ESTOQUE"),
    ("Atributo da variação", "variacao.nome", "Atributo_variacao_1"),
    ("Valor da variação", "variacao.nome", "Valor_variacao_1"),
]
SHEET_INDEX = {
    "shopee": {"SKU": 12, "TITULO_PRODUTO": 1, "EAN": 15, "NCM": 34, "ORIGEM_CODIGO": 37,
               "CEST": 39, "PESO": 26, "ALTURA": 29, "LARGURA": 28, "COMPRIMENTO": 27,
               "PREÇO POR": 10, "ESTOQUE": 11, "Atributo_variacao_1": 5, "Valor_variacao_1": 6},
    "amazon": {"SKU": 0, "EAN": 3, "NCM": 22, "ORIGEM_CODIGO": 24, "CEST": 31,
               "PESO": 7, "ALTURA": 80, "LARGURA": 78, "COMPRIMENTO": 76, "PREÇO POR": 50, "ESTOQUE": 46},
}


class AuditRequest(BaseModel):
    skus: list[str] = Field(min_length=3, max_length=3)
    marketplace: Literal["magalu", "shopee", "amazon"] = "shopee"


class AuditResponse(BaseModel):
    read_only: bool = True
    marketplace: str
    generated_at: str
    products: list[dict]
    findings: list[str]
    complete_live_comparison: bool


def _value(doc: dict, path: str):
    value = doc
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


@lru_cache(maxsize=1)
def _magalu_columns() -> dict:
    workbook = exporter.load_workbook(exporter.TEMPLATE_PATH, read_only=True)
    headers = exporter._headers(workbook["PRODUTO"], 3)
    workbook.close()
    return headers


def _magalu_cell(column, row_number):
    if column == "PREÇO POR":
        return f"PREÇO!D{row_number - 3}"
    if column == "ESTOQUE":
        return f"ESTOQUE!D{row_number - 3}"
    index = _magalu_columns().get(column)
    return f"PRODUTO!{exporter._col_letter(index)}{row_number - 2}" if index else None


def compare_fields(listed: dict, detail: dict, row: dict, marketplace: str, row_number: int,
                   parent_detail: dict = None) -> list[dict]:
    mapped = (exporter._shopee_rows([row])[0] if marketplace == "shopee" else
              exporter._amazon_rows([row])[0] if marketplace == "amazon" else None)
    result = []
    for label, path, column in FIELDS:
        list_value, detail_value = _value(listed, path), _value(detail, path)
        detail_origin = "filho" if parent_detail else "produto consultado"
        if parent_detail and detail_value in (None, "") and path not in {"codigo", "preco", "estoque.saldoVirtualTotal", "variacao.nome"}:
            detail_value = _value(parent_detail, path)
            detail_origin = "pai — fonte herdada na exportação"
        if marketplace == "magalu" and column == "ORIGEM_CODIGO":
            column = "ORIGEM_DO_PRODUTO"
        index = SHEET_INDEX.get(marketplace, {}).get(column)
        sheet_column = _magalu_cell(column, row_number) if marketplace == "magalu" else f"Modelo!{exporter._col_letter(index + 1)}{row_number}" if index is not None else None
        supported = sheet_column is not None
        sheet_value = row.get(column) if marketplace == "magalu" and supported else mapped[index] if supported else None
        status = "comparar"
        if not supported:
            status = "não exportado neste modelo"
        elif detail_value in (None, "") and sheet_value not in (None, ""):
            status = "origem alternativa ou valor fixo — revisar"
        elif sheet_value in (None, ""):
            status = "ausente na planilha"
        elif list_value in (None, "") and detail_value not in (None, ""):
            status = "disponível somente no detalhe"
        elif str(detail_value) == str(sheet_value):
            status = "coincide com detalhe"
        result.append({"field": label, "path": path, "list_value": list_value, "detail_value": detail_value,
                       "detail_origin": detail_origin, "sheet_value": sheet_value, "sheet_column": sheet_column, "status": status})
    return result


async def inspect_sku(sku: str, marketplace: str, group: int, row_offset: int = 0) -> dict:
    listed, detail, error = {}, {}, None
    try:
        response = await bling_service.bling_request("GET", "/produtos", params={"codigo": sku, "limite": 100})
        if response.status_code >= 400:
            raise RuntimeError(f"Listagem Bling HTTP {response.status_code}")
        listed = next((p for p in response.json().get("data", []) if str(p.get("codigo", "")).upper() == sku.upper()), {})
        if not listed:
            raise RuntimeError("SKU não encontrado na listagem Bling.")
        response = await bling_service.bling_request("GET", f"/produtos/{listed['id']}")
        if response.status_code >= 400:
            raise RuntimeError(f"Detalhe Bling HTTP {response.status_code}")
        detail = response.json().get("data") or {}
        if not detail.get("codigo"):
            raise RuntimeError("Detalhe do produto incompleto.")
    except Exception as exc:
        error = str(getattr(exc, "detail", exc))[:200]
    product = detail or await exporter._fallback_product_from_raw(sku)
    rows = (await exporter._build_parent_rows(product, group, False, True))["rows"] if product else []
    children = {str(child.get("codigo")): child for child in detail.get("variacoes", [])}
    compared_rows = []
    for index, row in enumerate(rows, 1):
        row_list, row_detail, parent_detail = listed, detail, None
        if row["SKU"] != sku:
            row_list, row_detail, parent_detail = {}, children.get(row["SKU"], {}), detail
            # Child balances/SKU must never be borrowed from the parent. Resolve
            # child detail when possible, retaining explicitly returned embedded fields.
            child_id = row_detail.get("id")
            if child_id:
                try:
                    response = await bling_service.bling_request("GET", f"/produtos/{child_id}")
                    child_full = response.json().get("data") or {} if response.status_code < 400 else {}
                    if child_full.get("codigo") == row["SKU"]:
                        row_detail = {**row_detail, **child_full}
                    response = await bling_service.bling_request("GET", "/produtos", params={"codigo": row["SKU"], "limite": 100})
                    if response.status_code < 400:
                        row_list = next((p for p in response.json().get("data", []) if p.get("codigo") == row["SKU"]), {})
                except Exception:
                    pass
        compared_rows.append({"sku": row["SKU"], "fields": compare_fields(row_list, row_detail, row, marketplace, 6 + row_offset + index, parent_detail)})
    return {"sku": sku, "live": bool(detail) and not error, "error": error,
            "sheet_source": "Bling + descrição armazenada" if detail else "Cache — não confirma o Bling atual",
            "rows": compared_rows}


@router.get("/sample-skus")
async def sample_skus() -> dict:
    return {"skus": await exporter._recent_skus(3)}


@router.post("/report", response_model=AuditResponse)
async def report(req: AuditRequest) -> AuditResponse:
    skus = list(dict.fromkeys(s.strip() for s in req.skus if s.strip()))
    if len(skus) != 3:
        raise HTTPException(422, "Informe exatamente 3 SKUs diferentes.")
    products = []
    row_offset = 0
    for idx, sku in enumerate(skus, 1):
        product = await inspect_sku(sku, req.marketplace, idx, row_offset)
        products.append(product)
        row_offset += len(product["rows"])
    return AuditResponse(
        marketplace=req.marketplace, generated_at=datetime.now(timezone.utc).isoformat(), products=products,
        complete_live_comparison=all(p["live"] for p in products),
        findings=[
            "Enriquecimento atual: PATCH não contém tributacao/ncm. NCM ausente não é preenchido por esse fluxo.",
            "Enriquecimento atual envia gtin e gtinEmbalagem vazios. Isso pode remover EAN existente; nenhuma correção aplicada nesta auditoria.",
            "Exportação lê NCM de tributacao.ncm do detalhe; fallback de cache não recupera tributacao.",
            "Shopee/Amazon atuais usam valores fixos fiscais e de medidas quando faltam dados (incluindo CSOSN 102, peso 0,1 kg e medidas 10 cm). Revisão necessária, sem correção automática.",
            "Categoria oficial Shopee não é preenchida. Modelo Amazon atual é de ofertas, não cadastro completo de novos produtos.",
            "Valores da planilha passam por conversões de unidades e fontes alternativas. Ausência na lista não comprova ausência no detalhe.",
        ],
    )