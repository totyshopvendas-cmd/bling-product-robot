"""Zero-stock report: independent reads; no calls to stock-sync writers."""
from audit_bling_reads import product_by_sku, stock_rows, now, ReadError
from supplier_stock_reader import collect_stock_snapshot


async def compare_item(item):
    row = {**item, "state": "unknown", "bling_observed_at": None, "balances": []}
    if item.get("supplier_stock") is None:
        row["reason"] = item.get("reason") or "Quantidade JohnDrop não confirmada; não tratada como zero."
        return row
    try:
        product = await product_by_sku(item["sku"])
        row["bling_observed_at"] = now()
        if not product:
            return {**row, "state": "not_found", "reason": "SKU não encontrado no Bling."}
        row["product_id"] = product["id"]
        row["balances"] = await stock_rows(product)
        row["bling_observed_at"] = now()
        balances = row["balances"]
        if product.get("formato") == "V" and len(balances) == 1:
            row["reason"] = "Produto pai sem lista de variações confirmada."
        elif any(b["physical"] is None or b["virtual"] is None for b in balances):
            row["reason"] = "Saldo físico ou virtual não confirmado em todos os IDs."
        elif any(b["physical"] != 0 or b["virtual"] != 0 for b in balances):
            row.update(state="divergent", reason="JohnDrop zerado; há saldo diferente de zero no Bling.")
        else:
            row.update(state="aligned", reason="Zero confirmado nos saldos físico e virtual de todos os IDs consultados.")
    except ReadError as exc:
        row["reason"] = str(exc)
    return row


async def run_report(progress, save_item):
    snapshot = await collect_stock_snapshot(progress)
    candidates = [x for x in snapshot["items"] if x.get("supplier_stock") in (0, None)]
    for index, item in enumerate(candidates, 1):
        await progress(f"Conferindo Bling: {index}/{len(candidates)} · {item['sku']}")
        await save_item(await compare_item(item))
    return {"supplier_total": len(snapshot["items"]), "complete": snapshot["complete"],
            "pages": snapshot["pages"], "scope": "Meus Produtos JohnDrop; saldos físico e virtual Bling, pai e filhos separados.",
            "notice": "Consulta somente leitura; nenhum estoque alterado."}