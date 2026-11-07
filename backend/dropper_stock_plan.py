"""Dropper stock allocation only. Never creates, renames or removes variations."""
import re
import unicodedata

from dropper_facts import extract_facts


def _key(value):
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return "".join(c for c in text if c.isalnum() and not unicodedata.combining(c))


def _quantity(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or int(value) != value:
        raise RuntimeError("Quantidade Dropper inválida; saldo preservado.")
    return int(value)


def allocate_entries(total, entries):
    """Same balanced split as JohnDrop: explicit amounts first, remainder only."""
    total = _quantity(total)
    result = [dict(entry) for entry in entries]
    for entry in result:
        qty = _quantity(entry.get("stock"))
        if entry.get("stock_status") == "out_of_stock":
            if qty not in (None, 0):
                raise RuntimeError("Opção esgotada com quantidade positiva; confira a fonte.")
            qty = 0
        entry["stock"] = qty
        entry["stock_source"] = "explicit" if qty is not None else "unknown"
    explicit = sum(e["stock"] for e in result if e["stock"] is not None)
    unknown = [e for e in result if e["stock"] is None]
    if total is not None:
        if explicit > total or (result and not unknown and explicit != total):
            raise RuntimeError("Soma das quantidades informadas diverge do total Dropper; saldo preservado.")
        if unknown:
            each, remainder = divmod(total - explicit, len(unknown))
            for index, entry in enumerate(unknown):
                entry.update(stock=each + (index < remainder), stock_source="balanced_remainder")
    return result


def source_total(product):
    facts = extract_facts(product.get("raw_description") or "")
    # Supplier uses Brazilian thousands separators; do not parse 1.250 as 1.
    header = re.split(r"\bDESCRIÇÃO\b", product.get("raw_description") or "", maxsplit=1, flags=re.I)[0]
    match = re.search(r"\bESTOQUE\s*:?\s*(\d{1,3}(?:\.\d{3})+|\d+)\b(?![.,]\d)", header, re.I)
    if match:
        return int(match.group(1).replace(".", ""))
    return _quantity(facts["stock"] if facts["stock"] is not None else product.get("stock"))


def _child_label(child):
    label = (child.get("variacao") or {}).get("nome") or ""
    if not label:
        label = re.split(r"\s+[—–-]\s+", child.get("nome") or "")[-1].strip()
    return label


def build_stock_plan(product, current, entries=None):
    """Map supplier evidence only to the children that already exist in Bling."""
    total = source_total(product)
    children = current.get("variacoes") or []
    if not children:
        if current.get("formato") == "V":
            raise RuntimeError("Bling não retornou os filhos; nenhum saldo alterado.")
        if total is None:
            raise RuntimeError("Estoque Dropper desconhecido; saldo preservado.")
        return [{"product_id": current["id"], "sku": current["codigo"], "value": current["codigo"],
                 "stock": total, "stock_source": "explicit"}]
    facts = extract_facts(product.get("raw_description") or "")
    source = [dict(e) for e in (entries or [])]
    # A structured supplier SKU/quantity takes precedence over inferred text.
    for item in facts["children"]:
        found = next((e for e in source if _key(e.get("axis")) == _key(item["axis"]) and _key(e["value"]) == _key(item["value"])), None)
        if found is not None:
            found.update(item)
        else:
            source.append(dict(item))
    if not source:
        # Stock-only fallback uses EXISTING children, not the variation detector.
        from bling_enrichment import _parse_variation_quantities
        names = [_child_label(child).split(":", 1)[-1].strip() for child in children]
        explicit = _parse_variation_quantities(product.get("raw_description") or "", names)
        source = [{"value": name, "stock": explicit.get(name), "product_id": child["id"]}
                  for child, name in zip(children, names)]
    targets, used = [], set()
    for entry in source:
        expected = _key(f"{entry.get('axis', '')}:{entry['value']}")
        matches = []
        for child in children:
            label = _child_label(child)
            code_match = entry.get("supplier_sku") and _key(child.get("codigo")) == _key(entry["supplier_sku"])
            label_match = _key(label) == expected or (":" not in label and _key(label) == _key(entry["value"]))
            if code_match or label_match or entry.get("product_id") == child["id"]:
                matches.append(child)
        if len(matches) != 1 or matches[0]["id"] in used:
            raise RuntimeError(f"Estoque {entry['value']}: correspondência única com filho Bling não confirmada.")
        child = matches[0]
        used.add(child["id"])
        targets.append({**entry, "product_id": child["id"], "sku": child.get("codigo") or str(child["id"])})
    if len(used) != len(children):
        raise RuntimeError("Conjunto de filhos difere da fonte Dropper; saldos preservados.")
    # Preserve supplier order, including where the indivisible remainder goes.
    return allocate_entries(total, targets)