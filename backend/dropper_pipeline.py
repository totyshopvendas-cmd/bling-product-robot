"""Complete create/repair flow, independent of JohnDrop enrichment side effects."""
from datetime import datetime, timezone
import re
import uuid

from db import db
import bling_service
from dropper_facts import extract_facts, detector_text, valid_gtin
from dropper_capture import refresh_products, verify_image
from dropper_content import content_for
from dropper_stock import resolve_deposit, set_balance, sync_product_stock
from dropper_stock_plan import allocate_entries, source_total
from dropper_images import missing_images
from robot_variations import build_variation_plan, apply_variation_plan
from title_cleaner import clean_title
from pricing_service import lookup_price


async def full_product(product_id):
    response = await bling_service.bling_request("GET", f"/produtos/{product_id}")
    if response.status_code >= 400 or not response.json().get("data", {}).get("id"):
        raise RuntimeError("Não foi possível confirmar o produto completo no Bling.")
    return response.json()["data"]


def image_urls(product):
    groups = (product.get("midia") or {}).get("imagens") or {}
    return list(dict.fromkeys(item.get("link") or item.get("linkExterno") for group in ("externas", "internas", "imagensURL")
                              for item in groups.get(group, []) if isinstance(item, dict) and (item.get("link") or item.get("linkExterno"))))


async def prepare(product, current, dry_run):
    facts = product["facts"] = extract_facts(product["raw_description"])
    content = await content_for(product, dry_run)
    issues = []
    images = []
    for url in product.get("images", [])[:12]:
        if await verify_image(url):
            images.append(url)
        else:
            issues.append("Uma foto do fornecedor não pôde ser acessada publicamente.")
    current_images = image_urls(current)
    missing = await missing_images(images, current_images)
    urls = list(dict.fromkeys(current_images + missing))
    if not urls:
        issues.append("Produto sem foto pública confirmada.")
    payload = {"nome": clean_title(product["raw_title"], preferred_code=product["sku"])["cleaned"],
               "descricaoCurta": content["short"], "descricaoComplementar": "\n".join(content["bullets"]) + "\n\n" + content["complement"],
               "condicao": 1, "tipoProducao": "T"}
    if urls and (missing or not current_images):
        payload["midia"] = {"imagens": {"imagensURL": [{"link": url} for url in urls]}}
    if facts["brand"]:
        payload["marca"] = facts["brand"]
    else:
        issues.append("Marca não informada pelo fornecedor.")
    if facts["ncm"]:
        payload["tributacao"] = {**(current.get("tributacao") or {}), "ncm": facts["ncm"]}
    else:
        issues.append("NCM não informado pelo fornecedor; fiscal não inventado.")
    if valid_gtin(facts["gtin"]):
        payload["gtin"] = facts["gtin"]
    elif facts["gtin"]:
        issues.append("EAN informado pelo fornecedor tem dígito verificador inválido; EAN existente preservado.")
    if facts["dimensions"]:
        payload["dimensoes"] = facts["dimensions"]
    elif not current.get("dimensoes") or not all((current.get("dimensoes") or {}).get(k) for k in ("altura", "largura", "profundidade")):
        issues.append("Dimensões logísticas não informadas; medidas técnicas não foram usadas como embalagem.")
    if facts["gross_weight"]:
        payload["pesoBruto"] = facts["gross_weight"]
    elif not current.get("pesoBruto"):
        issues.append("Peso bruto não informado; nenhum peso fictício aplicado.")
    if content["category_id"]:
        payload["categoria"] = {"id": content["category_id"]}
    elif not (current.get("categoria") or {}).get("id"):
        issues.append("Categoria Bling correspondente não confirmada; não foi criada categoria nova.")
    if product.get("cost"):
        lookup = await lookup_price(product["cost"])
        if lookup.found:
            payload["preco"] = lookup.sale_price_int / 100
        elif not current.get("preco"):
            issues.append("Preço de venda não encontrado na tabela; custo não usado como preço.")
    plan = build_variation_plan(detector_text(product), product["raw_title"])
    stock_entries = plan.get("entries") or []
    facts["stock"] = source_total(product)
    if plan["status"] == "ready":
        try:
            stock_entries = allocate_entries(facts["stock"], stock_entries)
        except RuntimeError as exc:
            plan.update(status="review", reason=str(exc))
    if plan["status"] == "review":
        issues.append(plan["reason"])
    if facts["stock"] is None and not facts["children"]:
        issues.append("Estoque do fornecedor desconhecido; não será convertido em zero.")
    return {"payload": payload, "issues": issues, "variation_plan": plan,
            "content_mode": content["mode"], "stock": facts["stock"], "stock_entries": stock_entries,
            "photos": len(urls), "facts": facts, "image_urls": urls}


def verify_payload(actual, payload):
    errors = []
    for key in ("nome", "descricaoCurta", "descricaoComplementar", "marca", "gtin", "gtinEmbalagem", "preco", "precoCusto", "pesoBruto", "pesoLiquido", "condicao", "tipoProducao"):
        if key in payload and str(actual.get(key, "")).strip() != str(payload[key]).strip():
            # JSON numeric types can differ (85.5/85.50).
            if key in {"preco", "precoCusto", "pesoBruto", "pesoLiquido"} and float(actual.get(key) or 0) == float(payload[key]):
                continue
            errors.append(f"Campo {key} não confirmado após gravação.")
    for key, field in [("tributacao", "ncm"), ("categoria", "id")]:
        if key in payload and str((actual.get(key) or {}).get(field)) != str(payload[key].get(field)):
            errors.append(f"Campo {key}.{field} não confirmado após gravação.")
    if "variacao" in payload:
        variation = actual.get("variacao") or {}
        if variation.get("nome") != payload["variacao"].get("nome"):
            errors.append("Nome da variação não confirmado.")
        if (variation.get("produtoPai") or {}).get("cloneInfo") != (payload["variacao"].get("produtoPai") or {}).get("cloneInfo"):
            errors.append("Independência dos dados da variação não confirmada.")
    for key, value in payload.get("dimensoes", {}).items():
        if str((actual.get("dimensoes") or {}).get(key)) != str(value):
            try:
                if float((actual.get("dimensoes") or {}).get(key)) == float(value):
                    continue
            except (ValueError, TypeError):
                pass
            errors.append(f"Dimensão {key} não confirmada após gravação.")
    if "midia" in payload:
        expected = {item["link"] for item in payload["midia"]["imagens"]["imagensURL"]}
        actual_urls = set(image_urls(actual))
        if expected - actual_urls:
            errors.append("Fotos solicitadas não correspondem aos links retornados pelo Bling; conversões de URL exigem conferência, não basta contar fotos.")
    return errors


async def confirm_payload(actual, payload):
    issues = verify_payload(actual, {key: value for key, value in payload.items() if key != "midia"})
    if "midia" in payload:
        expected = [item["link"] for item in payload["midia"]["imagens"]["imagensURL"]]
        if await missing_images(expected, image_urls(actual)):
            issues.append("Fotos solicitadas não foram confirmadas por conteúdo após a gravação.")
    return issues


async def _patch(product_id, payload):
    if not await confirm_payload(await full_product(product_id), payload):
        return []  # Do not repeat correct writes, especially inherited parent updates.
    response = await bling_service.bling_request("PATCH", f"/produtos/{product_id}", json=payload, retry_mutations=False)
    if 400 <= response.status_code < 500:
        raise RuntimeError(f"Bling recusou atualização (HTTP {response.status_code}); confira a prévia.")
    # A gateway timeout can occur AFTER a successful write. Confirm current data
    # independently; never blindly resend PATCH or infer success from HTTP alone.
    issues = await confirm_payload(await full_product(product_id), payload)
    if response.status_code >= 500 and issues:
        raise RuntimeError(f"Bling HTTP {response.status_code}: gravação não confirmada; não reenviada automaticamente.")
    return issues


async def checkpoint(product, **updates):
    progress = product.setdefault("_progress", {"stocks": [], "steps": [], "write_attempted": False})
    progress.update(updates)
    if product.get("_run_id"):
        await db.dropper_runs.update_one({"id": product["_run_id"]}, {"$set": {"current_progress": {"sku": product["sku"], **progress}, "updated_at": datetime.now(timezone.utc).isoformat()}})


async def apply_product(product, current, prepared):
    import dropper_bot as bot
    issues = list(prepared["issues"])
    payload, sku = prepared["payload"], product["sku"]
    product_id = current.get("id")
    await checkpoint(product, product_id=product_id)
    original_children = {}
    if current.get("variacoes"):
        if len(current["variacoes"]) > 20:
            raise RuntimeError("Mais de 20 filhos existentes: revisão necessária antes de alterar o pai.")
        # Parent updates can instantly propagate through cloneInfo. Snapshot all
        # original child values BEFORE touching the parent, not later in the loop.
        for child in current["variacoes"]:
            original = await full_product(child["id"])
            original_children[child["id"]] = original
            await db.dropper_before_changes.insert_one({"sku": child.get("codigo"), "product_id": child["id"], "parent_id": product_id,
                "before": original, "created_at": datetime.now(timezone.utc).isoformat()})
    if not product_id:
        if not prepared["photos"] or not payload.get("preco") or prepared["stock"] is None:
            raise RuntimeError("Novo cadastro bloqueado: faltam foto, preço ou estoque confirmado.")
        if prepared["variation_plan"]["status"] == "review":
            raise RuntimeError("Novo cadastro bloqueado: opções/estoques de variação precisam de revisão.")
        if any(entry.get("stock") is None for entry in prepared.get("stock_entries", prepared["variation_plan"].get("entries", []))):
            raise RuntimeError("Novo cadastro bloqueado: quantidades por variação não confirmadas.")
        body = {**payload, "codigo": sku, "tipo": "P", "situacao": "A", "formato": "S", "unidade": "UN"}
        await checkpoint(product, stage="create_requested", write_attempted=True)
        response = await bling_service.bling_request("POST", "/produtos", json=body, retry_mutations=False)
        if response.status_code >= 400:
            raise RuntimeError(f"Cadastro Bling HTTP {response.status_code}; não repetido automaticamente.")
        product_id = (response.json().get("data") or {}).get("id")
        if not product_id:
            raise RuntimeError("Bling não retornou o ID do cadastro.")
        await checkpoint(product, product_id=product_id, stage="created")
        saved = await full_product(product_id)
        issues += verify_payload(saved, {key: value for key, value in payload.items() if key != "midia"})
        if await missing_images([image["link"] for image in payload.get("midia", {}).get("imagens", {}).get("imagensURL", [])], image_urls(saved)):
            issues.append("Fotos do novo cadastro não confirmadas por conteúdo.")
    else:
        await db.dropper_before_changes.insert_one({"sku": sku, "product_id": product_id, "before": current,
                                                   "payload": payload, "created_at": datetime.now(timezone.utc).isoformat()})
        await checkpoint(product, stage="parent_patch_requested", write_attempted=True)
        issues += await _patch(product_id, payload)
    await checkpoint(product, stage="parent_checked", issues=list(issues))
    supplier = await bot.ensure_dropper_supplier()
    linked = await bot._link_dropper_supplier(product_id, product, supplier.get("id"))
    if linked not in {"created", "updated"}:
        issues.append("Vínculo do fornecedor não confirmado.")
    actual = await full_product(product_id)
    plan = prepared["variation_plan"]
    entries = prepared.get("stock_entries", plan.get("entries")) or []
    stock_results = []
    quantities_known = bool(entries) and all(isinstance(entry.get("stock"), int) and entry["stock"] >= 0 for entry in entries)
    if entries and plan["status"] == "ready" and not quantities_known:
        issues.append("Quantidades das variações não confirmadas; produto não será convertido nem terá saldo zerado.")
        plan.update(status="review", applied=False, stock_confirmed=False, reason=issues[-1])
    if entries and plan["status"] == "ready" and quantities_known:
        child_issue_start = len(issues)
        await resolve_deposit()
        new_children = not actual.get("variacoes") and actual.get("formato") != "V"
        if new_children:
            await checkpoint(product, stage="variation_creation_requested")
            from bling_variations import create_variations
            created = await create_variations(product_id, actual, [entry["value"] for entry in entries],
                                              parent_images=image_urls(actual), axis_by_name={entry["value"]: entry["axis"] for entry in entries},
                                              descriptive_codes=True, preserve_existing=True, apply_stock=False, clone_info=False, copy_images=False, retry_mutations=False)
            plan["created"] = created.get("created", 0)
            if plan["created"] != len(entries):
                issues.append("Nem todos os filhos foram criados; não haverá balanço com conjunto incompleto.")
            actual = await full_product(product_id)
            await checkpoint(product, stage="variations_created", variation_plan=plan)
        children = actual.get("variacoes") or []
        targets = []
        for entry in entries:
            expected = f"{entry['axis']}:{entry['value']}".casefold().replace(" ", "")
            matches = [child for child in children if str((child.get("variacao") or {}).get("nome") or "").casefold().replace(" ", "") == expected]
            if len(matches) != 1 or entry["stock"] is None:
                issues.append(f"Variação {entry['value']}: ID ou quantidade não confirmado; saldo preservado.")
                continue
            child = matches[0]
            child_full = original_children.get(child["id"]) or await full_product(child["id"])
            child_payload = {**payload, "nome": f"{payload['nome']} - {entry['axis']}: {entry['value']}"}
            # Parent barcode must not be cloned onto different child SKUs.
            child_payload.pop("gtin", None)
            if new_children and child_full.get("gtin") and child_full.get("gtin") == actual.get("gtin"):
                issues.append(f"Filho {entry['value']} herdou EAN do pai; código individual requer revisão.")
            if (child_full.get("variacao") or {}).get("produtoPai", {}).get("cloneInfo"):
                child_payload["variacao"] = {"nome": f"{entry['axis']}:{entry['value']}", "produtoPai": {"cloneInfo": False}}
                # Preserve values already visible on this existing child when
                # detaching inherited fields; never manufacture a new barcode.
                for key in ("gtin", "gtinEmbalagem", "pesoBruto", "pesoLiquido", "categoria", "dimensoes"):
                    if not new_children and child_full.get(key):
                        child_payload.setdefault(key, child_full[key])
            if product["facts"].get("ncm"):
                child_payload["tributacao"] = {**(child_full.get("tributacao") or {}), "ncm": product["facts"]["ncm"]}
            old_images = image_urls(child_full)
            missing_child_images = await missing_images(product.get("images") or image_urls(actual), old_images)
            if missing_child_images:
                urls = list(dict.fromkeys(old_images + missing_child_images))
                child_payload["midia"] = {"imagens": {"imagensURL": [{"link": url} for url in urls]}}
            else:
                child_payload.pop("midia", None)
            if child["id"] not in original_children:
                await db.dropper_before_changes.insert_one({"sku": child.get("codigo"), "product_id": child["id"], "parent_id": product_id,
                    "before": child_full, "payload": child_payload, "created_at": datetime.now(timezone.utc).isoformat()})
            await checkpoint(product, stage="child_patch_requested", child_id=child["id"])
            issues += await _patch(child["id"], child_payload)
            # Detaching cloneInfo can remove inherited-only photos. Verify the
            # child's own gallery and add only what is actually missing now.
            checked_child = await full_product(child["id"])
            missing_after = await missing_images(product.get("images") or image_urls(actual), image_urls(checked_child))
            if missing_after:
                own_urls = list(dict.fromkeys(image_urls(checked_child) + missing_after))
                await checkpoint(product, stage="child_photos_requested", child_id=child["id"])
                issues += await _patch(child["id"], {"midia": {"imagens": {"imagensURL": [{"link": url} for url in own_urls]}}})
            source_child = next((c for c in product["facts"]["children"] if c["value"] == entry["value"]), {})
            link = await bot._link_dropper_supplier(child["id"], {**product, "dropper_id": source_child.get("supplier_sku") or product["dropper_id"]}, supplier.get("id"))
            if link not in {"created", "updated"}:
                issues.append(f"Fornecedor do filho {entry['value']} não confirmado.")
            targets.append((child["id"], entry["stock"], child.get("codigo") or sku))
        if len(targets) == len(entries) == len(children):
            stock_results = await sync_product_stock(product, actual, plan.get("entries"), checkpoint=checkpoint)
            child_complete = len(issues) == child_issue_start
            plan.update(status="applied" if child_complete else "review", applied=True, stock_confirmed=True,
                        reason=f"{len(targets)} saldos conferidos; " + ("dados dos filhos confirmados." if child_complete else "fotos/campos dos filhos requerem revisão."))
        else:
            issues.append("Conjunto de filhos divergente; balanço interrompido para não atribuir saldo ao tamanho/cor errado.")
            plan.update(status="review", applied=False, stock_confirmed=False, reason=issues[-1])
    elif not actual.get("variacoes") and actual.get("formato") != "V" and plan["status"] == "no_variations":
        if prepared["stock"] is not None:
            deposit = await resolve_deposit()
            await checkpoint(product, stage="stock_requested", stock_target={"product_id": product_id, "quantity": prepared["stock"], "deposit_id": deposit})
            stock_results.append(await set_balance(product_id, prepared["stock"], sku, deposit))
            await checkpoint(product, stage="stock_verified", stocks=list(stock_results))
    elif actual.get("variacoes"):
        # Existing children can have their balances corrected independently of
        # variation creation/detection; no PATCH is performed by this helper.
        stock_results = await sync_product_stock(product, actual, plan.get("entries"), checkpoint=checkpoint)
        plan["stock_confirmed"] = True
    else:
        issues.append("Variações existentes/combinações sem correspondência segura: estoques preservados.")
    stock_errors = [result for result in stock_results if result.get("verified") is not True]
    stock_results = [result for result in stock_results if result.get("verified") is True]
    if stock_errors:
        issues.extend(f"Estoque {result.get('sku') or result.get('value')}: {result.get('error') or 'saldo não confirmado'}" for result in stock_errors)
        plan.update(status="review", stock_confirmed=False, stock_errors=stock_errors,
                    reason=f"{len(stock_results)} saldos confirmados; {len(stock_errors)} pendentes, sem repetir gravações.")
    await checkpoint(product, stage="finished", stocks=list(stock_results), stock_errors=stock_errors, issues=issues, variation_plan=plan)
    return {"sku": sku, "action": "partial" if issues else "repaired" if current else "created", "product_id": product_id,
            "issues": issues, "variation_plan": plan, "stocks": stock_results, "stock_errors": stock_errors, "photos": len(image_urls(await full_product(product_id))),
            "content_mode": prepared["content_mode"], "supplier_link": linked, "image_urls": image_urls(await full_product(product_id))}


async def run_pipeline(limit=5, dry_run=True, skus=None, repair_only=False):
    import dropper_bot as bot
    from dropper_source import select_source_skus
    skus = await select_source_skus(skus, repair_only)
    query = {"sku": {"$in": skus}} if skus else {}
    docs = await db[bot.COLLECTION].find(query, {"_id": 0}).sort("updated_at", -1).limit(limit).to_list(limit)
    if not docs:
        raise RuntimeError("Capture os produtos Dropper antes de cadastrar ou corrigir.")
    results = []
    run_id = str(uuid.uuid4())
    bot.dropper_state.run_id = run_id
    await db.dropper_runs.update_one({"id": run_id}, {"$set": {"dry_run": dry_run, "items": [], "status": "reading", "updated_at": datetime.now(timezone.utc).isoformat()}}, upsert=True)
    try:
        fresh = await refresh_products(docs, bot.dropper_state)
        if not fresh and not bot.dropper_state.stop_flag:
            raise RuntimeError('A fonte não retornou produtos atualizados; histórico não enviado ao Bling.')
    except Exception as exc:
        await db.dropper_runs.update_one({'id': run_id}, {'$set': {
            'status': 'blocked', 'error': str(exc)[:220], 'items': [],
            'updated_at': datetime.now(timezone.utc).isoformat(),
        }})
        raise RuntimeError(str(exc)[:220]) from None
    for product in fresh:
        if bot.dropper_state.stop_flag:
            break
        sku = product["sku"]
        product["_run_id"] = run_id
        bot.dropper_state.current = f"{'Prévia' if dry_run else 'Cadastro completo'}: {sku}"
        bot.dropper_state.processed += 1
        try:
            if product.get("capture_error"):
                raise RuntimeError(product["capture_error"])
            if product.get('source_refreshed') is not True:
                raise RuntimeError('Leitura atual da fonte não confirmada; histórico não enviado ao Bling.')
            existing = await bot._bling_product_exists(sku)
            if repair_only and not existing:
                raise RuntimeError("SKU não cadastrado no Bling; modo corrigir não cria novos produtos.")
            current = await full_product(existing["id"]) if existing else {}
            if current.get("idProdutoPai"):
                raise RuntimeError("Selecione o SKU pai para corrigir variações com segurança.")
            prepared = await prepare(product, current, dry_run)
            result = {"sku": sku, "action": "would_repair" if current else "would_create", **prepared} if dry_run else await apply_product(product, current, prepared)
        except Exception as exc:
            progress = product.get("_progress") or {}
            result = {**progress, "sku": sku, "action": "partial" if progress.get("write_attempted") else "error", "error": str(exc)[:250], "issues": list(progress.get("issues", [])) + [str(exc)[:250]]}
        if result["action"] in {"error", "partial"}:
            bot.dropper_state.failed += 1
        else:
            bot.dropper_state.success += 1
        results.append(result)
        await db.dropper_runs.update_one({"id": run_id}, {"$set": {"dry_run": dry_run, "items": results, "updated_at": datetime.now(timezone.utc).isoformat()}}, upsert=True)
        bot.dropper_state.last_preview = results
    ok = bool(results) and not any(r["action"] in {"error", "partial"} for r in results)
    await db.dropper_runs.update_one({"id": run_id}, {"$set": {"status": "stopped" if bot.dropper_state.stop_flag else "completed" if ok else "needs_review", "updated_at": datetime.now(timezone.utc).isoformat()}}, upsert=True)
    return {"ok": ok, "dry_run": dry_run, "items": results, "run_id": run_id}