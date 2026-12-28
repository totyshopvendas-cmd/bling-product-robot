"""Read-only, exact-SKU lookups. Unknown is never converted into zero."""
from datetime import datetime, timezone
import math
import bling_service


class ReadError(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


async def read(path, params=None):
    try:
        response = await bling_service.bling_request("GET", path, params=params)
        if response.status_code >= 400:
            raise ReadError(f"Consulta Bling não confirmada (HTTP {response.status_code}).")
        body = response.json()
        if "data" not in body:
            raise ReadError("Bling retornou dados incompletos.")
        return body["data"]
    except ReadError:
        raise
    except Exception:
        raise ReadError("Consulta Bling indisponível; confira a conexão em Configurações.") from None


async def product_by_sku(sku):
    rows = await read("/produtos", {"codigo": sku, "limite": 100})
    if not isinstance(rows, list):
        raise ReadError("Resposta de produtos não reconhecida.")
    matches = [p for p in rows if (p.get("codigo") or "").strip().casefold() == sku.strip().casefold()]
    if len(matches) > 1:
        raise ReadError("Mais de um cadastro com este SKU; conferência manual necessária.")
    if not matches:
        return None
    product = await read(f"/produtos/{int(matches[0]['id'])}")
    if not isinstance(product, dict) or (product.get("codigo") or "").strip().casefold() != sku.strip().casefold():
        raise ReadError("O produto retornado não corresponde ao SKU consultado.")
    return product


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


async def stock_rows(product):
    ids = [product["id"]] + [p.get("id") for p in product.get("variacoes", [])]
    if any(not value for value in ids):
        raise ReadError("Variações sem identificador confirmado.")
    ids = list(dict.fromkeys(int(value) for value in ids))
    rows = []
    for offset in range(0, len(ids), 50):
        data = await read("/estoques/saldos", [("idsProdutos[]", value) for value in ids[offset:offset + 50]])
        if not isinstance(data, list):
            raise ReadError("Resposta de estoque não reconhecida.")
        rows.extend(data)
    found = {str((r.get("produto") or {}).get("id")): r for r in rows}
    return [{"product_id": value, "kind": "parent" if value == int(product["id"]) else "variation",
             "physical": number(found.get(str(value), {}).get("saldoFisicoTotal")),
             "virtual": number(found.get(str(value), {}).get("saldoVirtualTotal"))} for value in ids]