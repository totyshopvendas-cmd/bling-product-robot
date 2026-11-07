"""Absolute balances in one confirmed deposit, verified by read-back (never blind retry)."""
import asyncio
import bling_service
import httpx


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


async def _confirm_balance(product_id, deposit_id, qty):
    """Bling may expose the old balance briefly. Retry GET only, never POST."""
    last_error = "Saldo após gravação diverge do fornecedor; revisão necessária."
    for delay in (0, 0.5, 1, 2):
        if delay:
            await asyncio.sleep(delay)
        try:
            after = await read_balance(product_id, deposit_id)
            if after == qty:
                return after
            last_error = "Saldo após gravação diverge do fornecedor; revisão necessária."
        except (RuntimeError, httpx.TransportError) as exc:
            last_error = str(exc)[:200]
    raise RuntimeError(f"{last_error} Confirmação pendente após leituras; gravação não reenviada.")


async def set_balance(product_id: int, qty: int, sku: str, deposit_id: int) -> dict:
    if qty is None or qty < 0:
        raise RuntimeError("Quantidade do fornecedor não confirmada.")
    before = await read_balance(product_id, deposit_id)
    if before != qty:
        try:
            response = await bling_service.bling_request("POST", "/estoques", json={
                "produto": {"id": product_id}, "deposito": {"id": deposit_id}, "operacao": "B",
                "quantidade": qty, "observacoes": f"Correção Dropper autorizada; fonte relida; SKU {sku}"}, retry_mutations=False)
        except httpx.TransportError:
            response = None  # The write may have succeeded: verify, never replay.
        if response is not None and 400 <= response.status_code < 500:
            raise RuntimeError(f"Saldo não gravado (HTTP {response.status_code}); não repetido automaticamente.")
    after = await _confirm_balance(product_id, deposit_id, qty)
    return {"before": before, "after": after, "deposit_id": deposit_id, "verified": True}


async def sync_product_stock(product, current, entries=None, checkpoint=None):
    """Only stock POSTs, all targets validated before the first write."""
    from dropper_stock_plan import build_stock_plan
    targets = build_stock_plan(product, current, entries)
    if any(t["stock"] is None for t in targets):
        raise RuntimeError("Faltam quantidades e total Dropper para dividir o estoque; saldos preservados.")
    deposit = await resolve_deposit()
    # Preflight every balance: a missing child must not cause a partial update.
    before = {str(t["product_id"]): await read_balance(t["product_id"], deposit) for t in targets}
    if checkpoint:
        await checkpoint(product, stage="stock_planned", stock_plan=targets, stock_before=before)
    results = []
    for index, target in enumerate(targets):
        if checkpoint:
            await checkpoint(product, stage="stock_requested", write_attempted=True,
                             stock_target={"product_id": target["product_id"], "sku": target["sku"], "quantity": target["stock"], "deposit_id": deposit},
                             stocks=[r for r in results if r["verified"]], stock_errors=[r for r in results if not r["verified"]])
        try:
            result = await set_balance(target["product_id"], target["stock"], target["sku"], deposit)
        except Exception as exc:
            # A single child cannot suppress the remaining colors/sizes.
            # Keep the failure explicit, with no guessed zero or success.
            result = {"before": before[str(target["product_id"])], "after": None,
                      "deposit_id": deposit, "verified": False, "quantity": target["stock"], "error": str(exc)[:240]}
        results.append({**result, "product_id": target["product_id"], "sku": target["sku"],
                        "value": target["value"], "stock_source": target["stock_source"]})
        if checkpoint:
            await checkpoint(product, stage="stock_verified" if result["verified"] else "stock_failed",
                             stocks=[r for r in results if r["verified"]], stock_errors=[r for r in results if not r["verified"]])
        if not result["verified"] and "HTTP 429" in result.get("error", "") and index + 1 < len(targets):
            # Pause before the NEXT child; the rejected write is NOT replayed.
            await asyncio.sleep(3)
    # For a V product, stock lives on children only. Do not write the source
    # total onto the parent or zero an ambiguous aggregate returned by Bling.
    return results