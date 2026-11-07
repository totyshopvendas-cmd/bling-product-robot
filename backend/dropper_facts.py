"""Supplier evidence only: fiscal/physical data never comes from AI."""
import re
from html import unescape


def extract_facts(text: str) -> dict:
    text = unescape(re.sub(r"<[^>]+>", " ", text or ""))
    header = re.split(r"\bDESCRIÇÃO\b", text, maxsplit=1)[0]
    def match(pattern, content=header):
        found = re.search(pattern, content, re.I)
        return re.sub(r"\s+", " ", found.group(1)).strip() if found else None
    brand = match(r"\bMarca\s*:?\s+(.+?)(?=\s+(?:Categoria|Classe|Unidade|EAN|NCM)\b)")
    category = match(r"\bCategoria\s*:?\s+(.+?)(?=\s+(?:Classe|Unidade|EAN|NCM|Marca)\b)")
    ncm = match(r"\bNCM\s*:?\s*(\d{4}\.?\d{2}\.?\d{2})\b")
    gtin = match(r"\b(?:EAN|GTIN)\s*:?\s*(\d{8,14})\b")
    stock = match(r"\bESTOQUE\s*:?\s*(\d+)\b") or match(r"\b(\d+)\s+em\s+estoque\b")
    facts = {"brand": brand, "category": category, "ncm": ncm, "gtin": gtin,
             "stock": int(stock) if stock is not None else None, "technical": {}, "children": []}
    section_match = re.search(r"varia[cç][õo]es\s+inclusas\s*:", header, re.I)
    if section_match:
        section = re.split(r"\b(?:Anunciar|TikTok|Onde você)\b", header[section_match.end():], maxsplit=1, flags=re.I)[0]
        for option, sku, qty in re.findall(r"(?:^|\s)([^\n—–]+?)\s+[—–-]\s+SKU\s+(ProdDP\d+)\s+(\d+)\s+un\b", section, re.I):
            option = re.sub(r"^.*?\d+\s+un\s+", "", option, flags=re.I).strip()
            if len(option) > 32:
                continue
            option = option if option.isdigit() else option.title()
            axis = "Tamanho" if re.fullmatch(r"\d{1,2}|PP|P|M|G|GG|XG|XGG", option, re.I) else "Cor"
            facts["children"].append({"value": option, "axis": axis, "supplier_sku": sku.upper(), "stock": int(qty)})
    description = re.split(r"\bDESCRIÇÃO\b", text, maxsplit=1)
    facts["description"] = (description[1] if len(description) > 1 else text).strip()
    for label in ["Material", "Solado", "Palmilha", "Linha", "Certificado de Aprovação", "Capacidade", "Voltagem", "Potência", "Composição"]:
        value = match(rf"(?:^|\n)\s*{re.escape(label)}\s*:\s*([^\n]{{1,180}})", facts["description"])
        if value:
            facts["technical"][label] = value
    # Only labelled package/product dimensions, never palmilha thickness or technical diameters.
    dims = {}
    for label, key in [("Altura", "altura"), ("Largura", "largura"), ("Comprimento|Profundidade", "profundidade")]:
        value = match(rf"\b(?:{label})\s+(?:da embalagem|do produto)\s*:\s*([\d.,]+)\s*cm\b", text)
        if value:
            dims[key] = float(value.replace(",", "."))
    facts["dimensions"] = {**dims, "unidadeMedida": 1} if len(dims) == 3 else None
    weight = match(r"\bPeso bruto\s*:\s*([\d.,]+)\s*kg\b", text)
    facts["gross_weight"] = float(weight.replace(",", ".")) if weight else None
    return facts


def detector_text(product: dict) -> str:
    text = product.get("raw_description") or ""
    facts = product.get("facts") or extract_facts(text)
    by_axis = {}
    for child in facts["children"]:
        by_axis.setdefault(child["axis"], []).append(f"{child['value']} ({child['stock']} unidades)")
    labels = {"Cor": "Cores", "Tamanho": "Tamanhos"}
    # Keep original disclaimers to preserve generic/axis-scoped choice blockers.
    return text + "\n" + "\n".join(f"{labels[axis]}: " + ", ".join(options) for axis, options in by_axis.items())


def valid_gtin(value):
    if not value or not value.isdigit() or len(value) not in {8, 12, 13, 14}:
        return False
    return (10 - sum(int(v) * (3 if i % 2 == 0 else 1) for i, v in enumerate(reversed(value[:-1]))) % 10) % 10 == int(value[-1])