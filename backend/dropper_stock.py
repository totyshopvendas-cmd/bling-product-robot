"""Absolute balances in one confirmed deposit, verified by read-back (never blind retry)."""
import bling_service


async def _data(path, params=None):
    response = await bling_service.bling_request("GET", path, params=params)
    if response.status_code >= 400:
        raise RuntimeError(f"Consulta de estoque HTTP {response.status_code}")
    return response.json().get("data")


async def resolve_deposit():
    deposits = await _data("/depositos") or []
    active = [d for d in deposits if d.get("situacao") not in {"I", "Inativo"}]
    defaults = [d for d in active if d.get("padrao") is True]
    if len(defaults) == 1:
        return defaults[0]["id"]
    if len(active) == 1:
        return active[0]["id"]
    raise RuntimeError("Não há um depósito padrão único; estoque requer revisão.")


async def read_balance(product_id, deposit_id):
    rows = await _data(f"/estoques/saldos/{deposit_id}", {"idsProdutos[]": [product_id]}) or []
    row = next((r for r in rows if (r.get("produto") or {}).get("id") == product_id), None)
    balance = row.get("saldoFisicoTotal", row.get("saldoFisico")) if row else None
    if balance is None:
        raise RuntimeError("Saldo do depósito não confirmado pela API.")
    return float(balance)


async def set_balance(product_id: int, qty: int, sku: str, deposit_id: int) -> dict:
    if qty is None or qty < 0:
        raise RuntimeError("Quantidade do fornecedor não confirmada.")
    before = await read_balance(product_id, deposit_id)
    if before != qty:
        response = await bling_service.bling_request("POST", "/estoques", json={
            "produto": {"id": product_id}, "deposito": {"id": deposit_id}, "operacao": "B",
            "quantidade": qty, "observacoes": f"Correção Dropper autorizada; fonte relida; SKU {sku}"}, retry_mutations=False)
        if 400 <= response.status_code < 500:
            raise RuntimeError(f"Saldo não gravado (HTTP {response.status_code}); não repetido automaticamente.")
    after = await read_balance(product_id, deposit_id)
    if after != qty:
        raise RuntimeError("Saldo após gravação diverge do fornecedor; revisão necessária.")
    return {"before": before, "after": after, "deposit_id": deposit_id, "verified": True}