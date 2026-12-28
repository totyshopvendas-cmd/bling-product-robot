"""Pricing table loader and lookup service.

Aceita CSV (separador ; ou ,) ou Excel (.xlsx) com as colunas:
  Custo do Catálogo; Preço da Loja; Preço de Venda

Para funcionar rápido no PC local (e não estourar o tempo do upload com
~100 mil linhas), a tabela fica em memória num dicionário compacto e é salva
num arquivo JSON pequeno em data/pricing_table.json.
"""
import asyncio
import bisect
import csv
import io
import json
import logging
import math
import re
import threading
from pathlib import Path
from typing import Optional

from models import PriceLookupResponse
from storage_paths import BACKEND_DIR, PROJECT_ROOT, pricing_data_dir

_log = logging.getLogger("pricing")

_LOCK = threading.RLock()
_TABLE: Optional[dict] = None  # cost_cents(int) -> [store_price(str), sale_price_int(int)]
_KEYS: Optional[list] = None   # chaves ordenadas (cache para lookup rápido)


def _table_file() -> Path:
    return pricing_data_dir() / "pricing_table.json"


def _legacy_table_file() -> Path:
    """Local antigo (backend/data) usado por versões anteriores do painel."""
    return BACKEND_DIR / "data" / "pricing_table.json"


def _read_table_file(path: Path) -> dict:
    data = {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("formato inválido (esperado uma lista de linhas)")
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        data[int(item[0])] = [str(item[1]), int(item[2])]
    return data


def _load() -> dict:
    global _TABLE, _KEYS
    if _TABLE is not None:
        return _TABLE
    with _LOCK:
        if _TABLE is not None:
            return _TABLE
        data = {}
        path = _table_file()
        candidates = [
            path,
            _legacy_table_file(),
            PROJECT_ROOT / "data" / "pricing_table.json",
        ]
        source = next((c for c in candidates if c.exists()), path)
        if source.exists():
            try:
                data = _read_table_file(source)
            except Exception as exc:
                # Não guarda tabela vazia em cache quando o arquivo existe mas
                # está ilegível/temporariamente bloqueado: tenta de novo depois.
                _log.error("Tabela de preços ilegível em %s: %s", source, exc)
                return {}
        _TABLE = data
        _KEYS = sorted(data.keys())
        return data


def _save(table: dict) -> None:
    path = _table_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [[c, v[0], v[1]] for c, v in sorted(table.items())]
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        # No Windows, antivírus/indexador pode segurar o arquivo destino por
        # alguns instantes; grava direto como fallback em vez de perder o upload.
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        path.write_text(payload, encoding="utf-8")


def _clean_number_text(value) -> str:
    text = str(value).strip().replace("\u00a0", " ")
    text = re.sub(r"(?i)r\$\s*", "", text).strip()
    return text


def _to_cents(value) -> int:
    if isinstance(value, bool):
        raise ValueError("valor inválido")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError("valor inválido")
        return int(round(float(value) * 100))
    text = _clean_number_text(value)
    if not text:
        raise ValueError("valor vazio")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        # "1.234" no formato brasileiro (milhar) sem centavos
        text = text.replace(".", "")
    return int(round(float(text) * 100))


def _to_store_price(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return ""
        return f"{float(value):.2f}".replace(".", ",")
    return _clean_number_text(value)


def _to_sale_int(value) -> int:
    if isinstance(value, bool):
        raise ValueError("valor inválido")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError("valor inválido")
        return int(round(float(value)))
    text = _clean_number_text(value)
    if not text:
        raise ValueError("valor vazio")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "")
    return int(round(float(text)))


def _read_xlsx_rows(content: bytes):
    """Lê a aba 'Tabela de Preços' (ou a primeira) de um arquivo .xlsx."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        if not wb.sheetnames:
            raise ValueError("planilha sem abas")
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


def _decode_csv(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Planilhas salvas pelo Excel em português costumam vir em cp1252/latin-1.
        try:
            return content.decode("cp1252")
        except UnicodeDecodeError:
            return content.decode("latin-1", errors="replace")


def _csv_rows(content: bytes):
    text = _decode_csv(content)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    first = lines[0] if lines else ""
    if ";" in first:
        delimiter = ";"
    elif "\t" in first:
        delimiter = "\t"
    elif "," in first:
        delimiter = ","
    else:
        delimiter = ";"
    return list(csv.reader(io.StringIO(text), delimiter=delimiter))


def _find_header_start(rows) -> int:
    for idx, row in enumerate(rows[:10]):
        if not row:
            continue
        first = str(row[0] or "").strip().lower()
        if first.startswith("custo"):
            return idx + 1
    return 0


def _import_sync(content: bytes) -> dict:
    global _TABLE, _KEYS
    if not content:
        return {"imported": 0, "errors": ["Arquivo vazio"]}
    if content[:2] == b"PK":
        try:
            rows = _read_xlsx_rows(content)
        except Exception as exc:
            return {"imported": 0, "errors": [f"Erro ao ler Excel: {exc}"]}
    elif content[:4] == b"\xd0\xcf\x11\xe0":
        return {
            "imported": 0,
            "errors": ["Arquivo .xls antigo não é suportado. Salve a planilha como .xlsx ou .csv e importe de novo."],
        }
    else:
        try:
            rows = _csv_rows(content)
        except Exception as exc:
            return {"imported": 0, "errors": [f"Erro ao ler CSV: {exc}"]}
    if not rows:
        return {"imported": 0, "errors": ["Arquivo vazio"]}

    start = _find_header_start(rows)
    table = {}
    errors = []
    for i, row in enumerate(rows[start:], start=start + 1):
        if row is None or all(c is None or str(c).strip() == "" for c in row):
            continue
        if len(row) < 3:
            if len(errors) < 20:
                errors.append(f"L{i}: colunas insuficientes")
            continue
        try:
            cost_cents = _to_cents(row[0])
            store_price = _to_store_price(row[1])
            sale_price_int = _to_sale_int(row[2])
            table[cost_cents] = [store_price, sale_price_int]
        except Exception as exc:
            if len(errors) < 20:
                errors.append(f"L{i}: {exc}")
            continue

    if not table:
        errors = errors[:20] or ["Nenhuma linha válida encontrada"]
        return {"imported": 0, "errors": errors}

    with _LOCK:
        try:
            _save(table)
        except Exception as exc:
            _log.exception("Falha ao salvar tabela de preços: %s", exc)
            return {"imported": 0, "errors": [f"Falha ao salvar a tabela: {exc}"]}
        _TABLE = table
        _KEYS = sorted(table.keys())
    return {"imported": len(table), "errors": errors[:20]}


async def import_csv(content: bytes) -> dict:
    """Importa CSV ou XLSX e salva a tabela. Devolve estatísticas."""
    return await asyncio.to_thread(_import_sync, content)


async def replace_table(rows) -> int:
    """Substitui a tabela inteira (usado pelo Restaurar Backup)."""
    global _TABLE, _KEYS
    table = {}
    for item in rows or []:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        table[int(item[0])] = [str(item[1]), int(item[2])]
    with _LOCK:
        _save(table)
        _TABLE = table
        _KEYS = sorted(table.keys())
    return len(table)


def _lookup_sync(cost: float) -> PriceLookupResponse:
    table = _load()
    try:
        cost_val = float(cost)
    except (TypeError, ValueError):
        cost_val = float("nan")
    if not math.isfinite(cost_val) or cost_val < 0:
        return PriceLookupResponse(
            cost=0.0, cost_cents=0, sale_price_int=0, store_price_brl="", found=False,
        )
    cost_cents = int(round(cost_val * 100))
    hit = table.get(cost_cents)
    if hit is None and table:
        with _LOCK:
            keys = _KEYS if _KEYS is not None else sorted(table.keys())
        idx = bisect.bisect_left(keys, cost_cents)
        if idx < len(keys):
            hit = table[keys[idx]]
    if hit is not None:
        return PriceLookupResponse(
            cost=cost_val,
            cost_cents=cost_cents,
            sale_price_int=int(hit[1]),
            store_price_brl=str(hit[0]),
            found=True,
        )
    return PriceLookupResponse(
        cost=cost_val,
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
