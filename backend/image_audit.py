"""Read-only gallery inspection. Bling has no documented per-image removal API."""
from db import db
from audit_bling_reads import product_by_sku, read, now, ReadError
from image_identity import inspect_gallery


async def audit_product(product, cache):
    result = await inspect_gallery(product, cache)
    return {"sku": product.get("codigo") or str(product["id"]), "name": product.get("nome") or "",
            "product_id": product["id"], "bling_observed_at": now(), **result,
            "state": "duplicates" if result["duplicate_count"] else "unknown" if result["unconfirmed_images"] else "clear",
            "reason": "Exclusão automática indisponível: a API Bling não garante remoção individual sem afetar a galeria.",
            "removal_supported": False}


async def run_report(skus, progress, save_item):
    if not skus:
        documents = await db.product_raw.find({"source": {"$in": [None, "johndrop"]}}, {"_id": 0, "sku": 1}).sort("updated_at", -1).limit(20).to_list(20)
        skus = [d["sku"] for d in documents if d.get("sku")]
    if not skus:
        raise ReadError("Nenhum SKU JohnDrop disponível para consultar. Informe os SKUs desejados.")
    cache, seen = {}, set()
    for index, sku in enumerate(skus, 1):
        await progress(f"Imagens: SKU {index}/{len(skus)} · {sku}")
        try:
            product = await product_by_sku(sku)
            if not product:
                await save_item({"sku": sku, "state": "not_found", "reason": "SKU não encontrado no Bling.", "bling_observed_at": now()})
                continue
            products = [product]
            for child in product.get("variacoes") or []:
                if child.get("id"):
                    try:
                        products.append(await read(f"/produtos/{int(child['id'])}"))
                    except ReadError as exc:
                        await save_item({"sku": child.get("codigo") or str(child["id"]), "parent_sku": sku, "state": "unknown", "reason": str(exc)})
            for full in products:
                if full["id"] in seen:
                    continue
                seen.add(full["id"])
                result = await audit_product(full, cache)
                if full["id"] != product["id"]:
                    result["parent_sku"] = sku
                await save_item(result)
        except ReadError as exc:
            await save_item({"sku": sku, "state": "unknown", "reason": str(exc), "bling_observed_at": now()})
    return {"scope": "SKUs consultados e suas variações; comparação exata de pixels, não por nome do arquivo.",
            "skus": skus, "complete": True, "removal_supported": False,
            "notice": "Fotos existentes não removidas: exclusão individual sem contrato seguro na API Bling. Reenvio automático bloqueado em galerias preenchidas."}