"""Platform checks and snapshot-based files; no marketplace publication."""
from io import BytesIO
import re
import zipfile
from openpyxl import Workbook, load_workbook
import magalu_export as exporter

PLATFORMS = [
    {"id": "shopee", "name": "Shopee", "platform": "shopee", "format": "Modelo Shopee · revisão obrigatória"},
    {"id": "amazon", "name": "Amazon", "platform": "amazon", "format": "Modelo de ofertas Amazon"},
    {"id": "kwai", "name": "Kwai", "platform": "kwai", "format": "Planilha de conferência · não é modelo oficial"},
    {"id": "magalu", "name": "Magazine Luiza", "platform": "magalu", "format": "Modelo Magazine Luiza"},
]


def validate_rows(rows: list[dict], platform: str, source: str) -> list[dict]:
    issues = []
    required = [("SKU", "SKU"), ("PREÇO POR", "Preço"), ("ESTOQUE", "Estoque"), ("NCM", "NCM")]
    if platform != "amazon":
        required += [("TITULO_PRODUTO", "Título"), ("DESCRICAO_ITEM", "Descrição"), ("IMAGEM_1", "Imagem")]
    if platform == "amazon":
        required += [("EAN", "EAN/GTIN reconhecido no catálogo Amazon")]
    required += [("PESO", "Peso"), ("ALTURA", "Altura"), ("LARGURA", "Largura"), ("COMPRIMENTO", "Comprimento")]
    for row in rows:
        if row.get("STOCK_CONFIRMED") is False:
            issues.append({"sku": row["SKU"], "field": "Estoque", "reason": "Saldo da linha não confirmado no Bling; opção pode vir apenas da descrição do fornecedor"})
        for key, label in required:
            value = row.get(key)
            missing = value in (None, "")
            if key in {"PESO", "ALTURA", "LARGURA", "COMPRIMENTO", "PREÇO POR"}:
                missing = missing or not isinstance(value, (int, float)) or value <= 0
            if key == "NCM":
                missing = len(str(value or "")) != 8
            if missing:
                issues.append({"sku": row["SKU"], "field": label, "reason": "Campo obrigatório ausente ou inválido"})
    if source != "bling":
        issues.append({"field": "Origem dos dados", "reason": "Cache: preço e estoque atuais não confirmados no Bling"})
    if platform == "shopee":
        issues.append({"field": "Categoria Shopee", "reason": "ID oficial da categoria precisa ser preenchido no portal/modelo"})
    if platform in {"shopee", "amazon", "magalu"}:
        issues.append({"field": "Fiscal e categoria", "reason": "Revisar tributação e requisitos de categoria; modelo contém valores padrão não confirmados"})
    if platform not in {"shopee", "amazon", "magalu"}:
        issues.append({"field": "Modelo oficial", "reason": "Modelo de importação não fornecido: arquivo apenas para conferência, não homologado para upload"})
    return issues


def stable_office_bytes(content: bytes) -> bytes:
    """Stable ZIP/core metadata; operational timestamps live in the saved job."""
    stream = BytesIO()
    with zipfile.ZipFile(BytesIO(content)) as original, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as result:
        for item in original.infolist():
            data = original.read(item.filename)
            if item.filename == "docProps/core.xml":
                data = re.sub(rb'(<dcterms:(?:created|modified)\b[^>]*>)[^<]+', rb'\g<1>2000-01-01T00:00:00Z', data)
            item.date_time = (2000, 1, 1, 0, 0, 0)
            result.writestr(item, data)
    return stream.getvalue()


def table_workbook(headers: list[str], rows: list[list], title: str) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = title
    for values in [headers, *rows]:
        sheet.append(values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"  # user content must never become spreadsheet formulas
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    stream = BytesIO(); workbook.save(stream)
    return stable_office_bytes(stream.getvalue())


def snapshot_workbook(platform: str, rows: list[dict]) -> tuple[bytes, str]:
    safe_rows = [{k: ("'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v)
                  for k, v in row.items()} for row in rows]
    if platform == "shopee":
        return stable_office_bytes(exporter._build_shopee_workbook(safe_rows)), "xlsx"
    if platform == "amazon":
        return stable_office_bytes(exporter._build_amazon_workbook(safe_rows)), "xlsm"
    if platform == "magalu":
        workbook = load_workbook(exporter.TEMPLATE_PATH)
        exporter._write_product_sheet(workbook["PRODUTO"], safe_rows)
        exporter._write_stock_sheet(workbook["ESTOQUE"], safe_rows)
        exporter._write_price_sheet(workbook["PREÇO"], safe_rows)
        stream = BytesIO(); workbook.save(stream)
        return stable_office_bytes(stream.getvalue()), "xlsx"
    keys = list(dict.fromkeys(k for row in rows for k in row))
    return table_workbook(keys, [[row.get(k) for k in keys] for row in rows], "Conferencia-nao-oficial"), "xlsx"