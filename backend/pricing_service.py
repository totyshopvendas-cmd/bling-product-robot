"""Pricing table loader and lookup service.

Aceita CSV (separador ;) ou Excel (.xlsx) com as colunas:
  Custo do Catálogo; Preço da Loja; Preço de Venda

Para funcionar rápido no PC local (e não estourar o tempo do upload com
~100 mil linhas), a tabela fica em memória num dicionário compacto e é salva
num arquivo JSON pequeno em data/pricing_table.json.
"""
import bisect
import csv
import io
import json
import threading
from pathlib import Path
from typing import Optional

from models import PriceLookupResponse
from storage_paths import pricing_data_dir

_LOCK = threading.Lock()
_TABLE: Optional[dict] = None  # cost_cents(int) -> [store_price(str), sale_price_int(int)]


def _table_file() -> Path:
    return pricing_data_dir() / "pricing_table.json"


def _load() -> dict:
    global _TABLE
    if _TABLE is not None:
        return _TABLE
    path = _table_file()
    data = {}
    try:
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            for cost, store, sale in raw:
                data[int(cost)] = [str(store), int(sale)]
    except Exception:
        data = {}
    _TABLE = data
    return data


def _save(table: dict) -> None:
    path = _table_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [[c, v[0], v[1]] for c, v in sorted(table.items())]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def _to_cents(value) -> int:
    if isinstance(value, (int, float)):
        return int(round(float(value) * 100))
    value = str(value).strip()
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    return int(round(float(value) * 100))


def _to_store_price(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}".replace(".", ",")
    return str(value).strip()


def _to_sale_int(value) -> int:
    if isinstance(value, (int, float)):
        return int(round(float(value)))
    text = str(value).strip()
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    return int(round(float(text)))


def _read_xlsx_rows(content: bytes):
    """Lê a aba 'Tabela de Preços' (ou a primeira) de um arquivo .xlsx."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        ws = None
        for name in wb.sheetnames:
            low = name.lower()
            if "tabela" in low and "pre" in low:
                ws = wb[name]
                break
        if ws is None:
            ws = wb[wb.sheetnames[0]]
        return [list(row) for row in ws.iter_rows(values_only=True)]
    finally:
        try:
            wb.close()
        except Exception:
            pass


async def import_csv(content: bytes) -> dict:
    """Importa CSV ou XLSX e salva a tabela. Devolve estatísticas."""
    if content[:2] == b"PK":
        try:
            rows = _read_xlsx_rows(content)
        except Exception as exc:
            return {"imported": 0, "errors": [f"Erro ao ler Excel: {exc}"]}
    else:
        text = content.decode("utf-8-sig", errors="replace")
        rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    if not rows:
        return {"imported": 0, "errors": ["Arquivo vazio"]}

    first = [str(c or "").strip().lower() for c in rows[0]]
    start = 1 if any(c.startswith("custo") for c in first) else 0

    table = {}
    errors = []
    for i, row in enumerate(rows[start:], start=start + 1):
        if row is None or all(c is None or str(c).strip() == "" for c in row):
            continue
        if len(row) < 3:
            errors.append(f"L{i}: colunas insuficientes")
            continue
        try:
            cost_cents = _to_cents(row[0])
            store_price = _to_store_price(row[1])
            sale_price_int = _to_sale_int(row[2])
            table[cost_cents] = [store_price, sale_price_int]
        except Exception as e:
            errors.append(f"L{i}: {e}")
            if len(errors) > 20:
                break

    with _LOCK:
        _save(table)
        global _TABLE
        _TABLE = table
    return {"imported": len(table), "errors": errors[:20]}


def _lookup_sync(cost: float) -> PriceLookupResponse:
    table = _load()
    cost_cents = int(round(cost * 100))
    hit = table.get(cost_cents)
    if hit is None:
        keys = sorted(table.keys())
        idx = bisect.bisect_left(keys, cost_cents)
        if idx < len(keys):
            hit = table[keys[idx]]
    if hit is not None:
        return PriceLookupResponse(
            cost=cost,
            cost_cents=cost_cents,
            sale_price_int=int(hit[1]),
            store_price_brl=str(hit[0]),
            found=True,
        )
    return PriceLookupResponse(
        cost=cost,
        cost_cents=cost_cents,
        sale_price_int=0,
        store_price_brl="",
        found=False,
    )


async def lookup_price(cost: float) -> PriceLookupResponse:
    return _lookup_sync(cost)


def count() -> int:
    return len(_load())


def export_rows():
    """Lista ordenada de (cost_cents, store_price, sale_price_int)."""
    table = _load()
    return [(c, table[c][0], table[c][1]) for c in sorted(table.keys())]


async def stats() -> dict:
    table = _load()
    keys = sorted(table.keys())
    first = [{"cost_cents": c, "store_price_brl": table[c][0], "sale_price_int": table[c][1]} for c in keys[:5]]
    last = [{"cost_cents": c, "store_price_brl": table[c][0], "sale_price_int": table[c][1]} for c in keys[-5:]]
    return {"count": len(table), "first": first, "last": last}
