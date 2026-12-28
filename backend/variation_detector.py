"""Smart variation detector for supplier descriptions.

Read-only analyzer used by /api/variations/analyze. It does not create or edit
products; it only explains whether each axis should become Bling variations.
"""
from __future__ import annotations

import re
from html import unescape
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field


router = APIRouter(prefix="/variations", tags=["variations"])


class VariationAnalyzeRequest(BaseModel):
    description: str = Field(default="")
    title: str = Field(default="")


class VariationOption(BaseModel):
    value: str
    stock: Optional[int] = None
    stock_status: str = "unknown"
    evidence: str = ""


class AxisAnalysis(BaseModel):
    axis: str
    should_create: bool
    blocked: bool = False
    block_scope: str = "none"
    block_reason: str = ""
    decision_reason: str
    options: list[VariationOption] = Field(default_factory=list)
    ignored: list[str] = Field(default_factory=list)


class VariationAnalyzeResponse(BaseModel):
    ok: bool = True
    should_create_any: bool
    summary: str
    axes: list[AxisAnalysis]
    blockers: list[dict] = Field(default_factory=list)


COLOR_WORDS = {
    "preto", "preta", "branco", "branca", "rosa", "pink", "azul", "verde", "amarelo", "amarela",
    "vermelho", "vermelha", "cinza", "ciano", "roxo", "roxa", "lilás", "lilas", "laranja",
    "marrom", "bege", "dourado", "dourada", "prata", "prateado", "prateada", "vinho", "caramelo",
    "castor", "turquesa", "grafite", "transparente", "colorido", "colorida", "neon", "militar",
    "claro", "clara", "escuro", "escura", "marinho", "bebê", "bebe", "fluorescente", "rose", "rosé",
}

SIZE_WORDS = {
    "pp", "p", "m", "g", "gg", "xg", "xgg", "eg", "exg", "xs", "s", "l", "xl", "xxl",
    "pequeno", "pequena", "médio", "medio", "média", "media", "grande", "infantil", "adulto",
    "único", "unico", "plus", "mini", "max", "maxi",
}

GENERIC_BLOCKERS = [
    (r"conforme\s+(?:a\s+)?disponibilidade\s+(?:do\s+|de\s+|em\s+)?estoque", "envio conforme disponibilidade do estoque"),
    (r"de\s+acordo\s+com\s+(?:o\s+|a\s+)?(?:estoque|disponibilidade)", "envio de acordo com estoque/disponibilidade"),
    (r"a\s+escolha\s+fica\s+a\s+crit[eé]rio\s+da\s+loja", "a escolha fica a critério da loja"),
    (r"n[aã]o\s+(?:é|e)\s+poss[ií]vel\s+escolher", "não é possível escolher"),
    (r"sem\s+op[cç][aã]o\s+de\s+escolha", "sem opção de escolha"),
    (r"envio\s+aleat[óo]rio", "envio aleatório"),
    (r"escolha\s+aleat[óo]ria", "escolha aleatória"),
    (r"enviad[oa]s?\s+(?:de\s+forma\s+)?aleatoriamente", "envio aleatório"),
    (r"enviad[oa]s?\s+(?:de\s+forma\s+)?aleat[óo]ri[ao]s?", "envio aleatório"),
    (r"(?:cores?|modelos?|tamanhos?|estampas?)\s+(?:(?:s[aã]o|ser[aã]o)\s+)?aleat[óo]ri[ao]s?", "opções aleatórias"),
    (r"\bsortid[ao]s?\b", "sortido/sortida"),
    (r"(?<=\d)sortid[ao]s?\b", "sortido/sortida no código do produto"),
]

AXIS_ALIASES = {
    "Cor": ["cor", "cores", "color", "colorido", "colorida"],
    "Tamanho": ["tamanho", "tamanhos", "tam"],
    "Modelo": ["modelo", "modelos", "tema", "temas", "estampa", "estampas", "versão", "versao", "versões", "versoes"],
    "Medida": ["medida", "medidas", "capacidade", "capacidades", "volume", "volumes", "comprimento", "comprimentos", "voltagem", "voltagens", "tensão", "tensões"],
}

TRIGGERS = {
    "Cor": [
        r"(?:dispon[ií]ve(?:l|is)|vendid[oa]s?|op[çc][õo]es?)\s+(?:nas?|em|de)?\s*cores?\s*: ?",
        r"dispon[ií]vel\s+(?:nas?|em)?\s*cor\s*: ?",
        r"cores?\s+(?:dispon[ií]ve(?:l|is)|inclusas?)\s*: ?",
        r"^\s*cores?\s*: ?",
        r"\bcores?\s*: ?",
    ],
    "Tamanho": [
        r"(?:dispon[ií]ve(?:l|is)|vendid[oa]s?|op[çc][õo]es?)\s+(?:nos?|em|de)?\s*tamanhos?\s*: ?",
        r"tamanhos?\s+(?:dispon[ií]ve(?:l|is)|inclusos?)\s*: ?",
        r"^\s*tamanhos?\s*: ?",
        r"\btamanhos?\s*: ?",
    ],
    "Modelo": [
        r"(?:dispon[ií]ve(?:l|is)|vendid[oa]s?|op[çc][õo]es?)\s+(?:nos?|em|de)?\s*(?:modelos?|temas?|estampas?|vers(?:ã|a)o(?:es|ões)?)\s*: ?",
        r"(?:modelos?|temas?|estampas?|vers(?:ã|a)o(?:es|ões)?)\s+(?:dispon[ií]ve(?:l|is)|inclusos?)\s*: ?",
        r"^\s*(?:modelos?|temas?|estampas?)\s*: ?",
        r"\b(?:modelos?|temas?|estampas?)\s*: ?",
    ],
    "Medida": [
        r"\bvaria[cç][õo]es\s+dispon[ií]veis\s*: ?",
        r"\b(?:voltagens|tens[õo]es)\s+dispon[ií]veis\s*: ?",
        r"(?:dispon[ií]ve(?:l|is)|vendid[oa]s?|op[çc][õo]es?)\s+(?:nas?|em|de)?\s*(?:medidas?|capacidades?|volumes?)\s*: ?",
        r"(?:medidas?|capacidades?|volumes?)\s+(?:dispon[ií]ve(?:l|is)|inclusas?)\s*: ?",
        r"^\s*(?:medidas?|capacidades?|volumes?)\s*: ?",
        r"\b(?:medidas?|capacidades?|volumes?)\s*: ?",
    ],
}


def _strip_accents_light(text: str) -> str:
    return (text or "").replace("á", "a").replace("ã", "a").replace("â", "a").replace("à", "a") \
        .replace("é", "e").replace("ê", "e").replace("í", "i").replace("ó", "o").replace("õ", "o") \
        .replace("ô", "o").replace("ú", "u").replace("ç", "c")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _title_case(value: str) -> str:
    special = {"pp": "PP", "p": "P", "m": "M", "g": "G", "gg": "GG", "xg": "XG", "xs": "XS", "xl": "XL", "xxl": "XXL", "ml": "ml", "l": "L"}
    words = []
    for w in re.split(r"\s+", value.strip()):
        key = w.lower()
        words.append(special.get(key, w.capitalize()))
    return " ".join(words)


def _axis_from_context(fragment: str) -> Optional[str]:
    low = _strip_accents_light(fragment.lower())
    for axis, aliases in AXIS_ALIASES.items():
        if any(re.search(rf"\b{re.escape(_strip_accents_light(a.lower()))}\b", low) for a in aliases):
            return axis
    return None


def _sentence_around(text: str, start: int, end: int) -> str:
    left_candidates = [text.rfind(mark, 0, start) for mark in [".", "\n", ";"]]
    right_candidates = [idx for idx in [text.find(mark, end) for mark in [".", "\n", ";"]] if idx != -1]
    left = max(left_candidates) + 1 if max(left_candidates) != -1 else 0
    right = min(right_candidates) if right_candidates else len(text)
    return text[left:right]


def _detect_blockers(text: str) -> tuple[dict[str, str], list[dict]]:
    axis_blocks: dict[str, str] = {}
    found = []
    low = text.lower()

    specific = [
        ("Cor", r"\bcor(?:es)?\s+(?:[úu]nica|fixa|aleat[óo]ria|sortid[ao]s?)\b", "bloqueio específico de cor"),
        ("Tamanho", r"\btamanho\s+(?:[úu]nico|fixo|padr[ãa]o)\b", "tamanho único/fixo"),
        ("Modelo", r"\bmodelo(?:s)?\s+(?:[úu]nico|fixo|aleat[óo]rio|sortid[ao]s?)\b", "bloqueio específico de modelo"),
        ("Medida", r"\bmedida\s+(?:[úu]nica|fixa|padr[ãa]o)\b", "bloqueio específico de medida"),
    ]
    for axis, pat, reason in specific:
        if re.search(pat, low, re.IGNORECASE):
            axis_blocks[axis] = reason
            found.append({"axis": axis, "scope": "axis", "reason": reason})

    short_stock = r"conforme\s+(?:o\s+)?estoque"
    blocker_patterns = GENERIC_BLOCKERS + [(short_stock, "envio conforme estoque")]
    for pat, reason in blocker_patterns:
        for match in re.finditer(pat, low, re.IGNORECASE):
            sentence = _sentence_around(low, match.start(), match.end())
            axes = [axis for axis, aliases in AXIS_ALIASES.items()
                    if any(re.search(rf"\b{re.escape(alias)}\b", sentence, re.IGNORECASE) for alias in aliases)]
            if axes:
                for axis in axes:
                    axis_blocks[axis] = reason
                    found.append({"axis": axis, "scope": "axis", "reason": reason})
            else:
                for ax in AXIS_ALIASES:
                    axis_blocks[ax] = reason
                found.append({"axis": "Todos", "scope": "all", "reason": reason})
    return axis_blocks, found


def _is_dimension_technical(value: str) -> bool:
    low = value.lower()
    if re.search(r"\d+\s*[x×]\s*\d+", low):
        return True
    if re.search(r"\b(?:altura|largura|comprimento|profundidade|dimens(?:ão|ao|ões|oes)|peso\s+do\s+produto)\b", low):
        return True
    return False


def _is_sku_like(value: str) -> bool:
    if re.search(r"\b(?:sku|c[oó]digo|ref\.?|proddp\d+)\b", value, re.IGNORECASE):
        return True
    stripped = value.strip()
    if re.search(r"\d", stripped) and re.search(r"[A-Za-z]", stripped) and not re.fullmatch(r"\d+(?:[,.]\d+)?\s*(?:ml|l|cm|m|kg|g|mm|v)", stripped, re.IGNORECASE):
        return True
    return False


def _looks_like_color(value: str) -> bool:
    words = [_strip_accents_light(w.lower()) for w in value.split()]
    color_set = {_strip_accents_light(w) for w in COLOR_WORDS}
    connector_words = {"com", "e"}
    words = [w for w in words if w not in connector_words]
    return bool(words) and all(w in color_set for w in words)


def _looks_like_size(value: str) -> bool:
    low = _strip_accents_light(value.lower()).strip()
    if re.fullmatch(r"\d{1,2}", low) and 1 <= int(low) <= 70:
        return True  # numeric apparel/footwear sizes, only within a size-triggered list
    if low in {_strip_accents_light(w) for w in SIZE_WORDS}:
        return True
    if re.fullmatch(r"(?:pp|p|m|g|gg|xg|xgg|xs|s|l|xl|xxl)(?:\s*/\s*(?:pp|p|m|g|gg|xg|xgg|xs|s|l|xl|xxl))*", low, re.IGNORECASE):
        return True
    return False


def _looks_like_measure_option(value: str) -> bool:
    low = value.lower().strip()
    if _is_dimension_technical(low):
        return False
    return bool(re.fullmatch(r"\d+(?:[,.]\d+)?\s*(?:ml|l|litros?|cm|m|metros?|mm|kg|g|gramas?|v)", low, re.IGNORECASE))


def _clean_candidate(value: str) -> str:
    value = re.sub(r"^[\-–—•*▪●✔→]+", "", value or "")
    value = re.sub(r"\([^)]*(?:esgotad[oa]|sem estoque|indispon[ií]vel)[^)]*\)", " (esgotado)", value, flags=re.IGNORECASE)
    value = re.sub(r"\s+", " ", value).strip(" -–—:.;")
    value = re.sub(r"\bSKU\s+ProdDP\d+\b", "", value, flags=re.IGNORECASE).strip(" -–—:.;")
    return value


def _base_option_name(value: str) -> str:
    base = re.sub(r"\([^)]*(?:esgotad[oa]|sem estoque|indispon[ií]vel|\d+\s*(?:un|und|unid|pcs|peças?))[^)]*\)", "", value, flags=re.IGNORECASE)
    base = re.sub(r"\s*[\-–:]\s*(?:\d{1,5}\s*(?:un|und|unds|unid|unids|unidade?s?|pcs|peças?|pçs?)|esgotad[oa]|sem\s+estoque|indispon[ií]vel)\b.*$", "", base, flags=re.IGNORECASE)
    return base.strip(" -–—:.;")


def _split_options(body: str) -> list[str]:
    # Watch descriptions label the color of the case/bezel, not two options.
    body = re.sub(r"\bcaixa\s*/\s*bisel\s+", "", body, flags=re.IGNORECASE)
    chunks = re.split(r"\s*(?:(?<!\d),|,(?!\d)|;|\n|/|\s+\|\s+|\s+e\s+|\s+ou\s+)\s*", body, flags=re.IGNORECASE)
    out = []
    for chunk in chunks:
        c = _clean_candidate(chunk)
        if c:
            out.append(c)
    return out


def _extract_body_after_trigger(text: str, axis: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for pat in TRIGGERS[axis]:
        for m in re.finditer(pat, text, re.IGNORECASE | re.MULTILINE):
            rest = text[m.end():]
            lines = rest.splitlines()
            item_lines = []
            first_raw = (lines[0] if lines else "").strip(" :")
            first = _cut_at_boundary(lines[0] if lines else "", axis).strip(" :")
            if first:
                item_lines.append(first)
            # Only look at later lines when the trigger label had nothing after it
            # on its own line (e.g. "Cores disponiveis:\n- Preto\n- Branco"). A bare
            # single value right after the label (e.g. "Modelo: AL-2992") is a spec
            # field, not the start of a list, so it must never pull in later prose.
            following = lines[1:40] if not first_raw else []
            for line in following:
                stripped = line.strip()
                if not stripped:
                    continue
                if _is_boundary_line(stripped, axis):
                    break
                if len(stripped) > 70 and not re.match(r"^[-–—•*]", stripped):
                    break
                item_lines.append(stripped)
            body = "\n".join(item_lines)
            for opt in _split_options(body):
                found.append((opt, opt))
    return found


def _is_boundary_line(line: str, current_axis: str) -> bool:
    line = re.sub(r"^[\s\-–—•*▪●✔→]+", "", line)
    # Technical fields and paragraphs never extend an empty variation heading.
    if ":" in line and not re.match(r"^[^:]+:\s*(?:\d+\s*(?:un|und|unds|unid|unids|unidades?)?|esgotad[oa]|sem\s+estoque|indispon[ií]vel)\.?$", line, re.IGNORECASE):
        return True
    boundary = r"^(garantia|validade|medidas?|dimens|peso|descri[cç][aã]o|caracter[íi]sticas?|conte[úu]do|informa[cç][õo]es?|marca|fabricante|ean|ncm)\b"
    if re.match(boundary, line, re.IGNORECASE):
        return True
    for axis, aliases in AXIS_ALIASES.items():
        if axis != current_axis and any(re.match(rf"^{re.escape(a)}\b\s*: ?", line, re.IGNORECASE) for a in aliases):
            return True
    return False


def _cut_at_boundary(text: str, current_axis: str) -> str:
    cut = len(text)
    boundary_pieces = [r"[.!?](?=\s|$)", r"\bgarantia\s*:", r"\bdescri[cç][aã]o\s*:", r"\bmedidas?\s+do\s+produto\s*:", r"\bdimens",
                       r"\b(?:quantidade|altura(?:\s+aproximada)?|largura|peso(?:\s+do\s+produto)?|material|unidade|ean|ncm|sku|conte[úu]do)\s*:"]
    for axis, aliases in AXIS_ALIASES.items():
        if axis != current_axis:
            boundary_pieces.extend([
                rf"\b{re.escape(a)}\s*:",
                rf"\b{re.escape(a)}\s+(?:dispon[ií]ve(?:l|is)|inclus[oa]s?|vendid[oa]s?)\s*:",
            ] for a in aliases)
    flattened = []
    for piece in boundary_pieces:
        if isinstance(piece, list):
            flattened.extend(piece)
        else:
            flattened.append(piece)
    for piece in flattened:
        m = re.search(piece, text, re.IGNORECASE)
        if m:
            cut = min(cut, m.start())
    return text[:cut].rstrip(" .;\n")


def _stock_for_option(name: str, evidence: str, full_text: str) -> tuple[Optional[int], str]:
    name_re = re.escape(name)
    # Evidence belongs to this exact option. Scanning the entire description with
    # a permissive suffix can transfer another color's zero stock (Azul / Rosa).
    combined = evidence
    if re.search(rf"(?<!\w){name_re}\s*(?:\(|[-–:]|\s)\s*(esgotad[oa]|sem\s+estoque|indispon[ií]vel)\b", combined, re.IGNORECASE):
        return 0, "out_of_stock"
    unit_re = r"(?:un|und|unds|unid|unids|unidade?s?|pcs|peças?|pçs?)"
    patterns = [
        rf"{name_re}\s*\(\s*(\d{{1,5}})\s*{unit_re}?\s*\)",
        rf"{name_re}\s*[\-–:]\s*(\d{{1,5}})\s*{unit_re}?",
        rf"(\d{{1,5}})\s*{unit_re}\s+(?:de\s+)?{name_re}\b",
    ]
    for pat in patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            return int(m.group(1)), "explicit_quantity"
    return None, "unknown"


def _valid_for_axis(axis: str, value: str) -> tuple[bool, str]:
    base = _base_option_name(value)
    if not base:
        return False, "vazio após limpeza"
    if _is_sku_like(base):
        return False, "parece SKU/código, não variação"
    if ":" in base or re.fullmatch(r"[\d\s.,]+", base) and axis == "Modelo":
        return False, "campo técnico, não opção escolhível"
    if axis == "Medida" and _is_dimension_technical(base):
        return False, "medida técnica/dimensão do produto"
    if axis == "Modelo" and _looks_like_measure_option(base):
        return False, "valor técnico, não modelo escolhível"
    if len(base.split()) > 4:
        return False, "frase longa/descritiva"
    if axis == "Cor" and not _looks_like_color(base):
        return False, "não parece cor escolhível"
    if axis == "Tamanho" and not _looks_like_size(base):
        return False, "não parece tamanho escolhível"
    if axis == "Medida" and not _looks_like_measure_option(base):
        return False, "não parece medida/capacidade escolhível"
    if axis == "Modelo" and any(w.lower() in {"produto", "estoque", "lote", "tela"} for w in base.split()):
        return False, "termo operacional, não modelo"
    return True, "opção válida"


def _format_option(axis: str, value: str) -> str:
    display = _title_case(value)
    if axis == "Medida":
        if re.fullmatch(r"\d+\s*v", value, re.IGNORECASE):
            return re.sub(r"\s+", "", value).lower()
        display = re.sub(r"\b(\d+(?:[,.]\d+)?)\s*l\b", lambda m: f"{m.group(1)} L" if " " in m.group(0) else f"{m.group(1)}L", display, flags=re.IGNORECASE)
        display = re.sub(r"\b(\d+(?:[,.]\d+)?)\s*ml\b", lambda m: f"{m.group(1)}ml" if " " not in m.group(0) else f"{m.group(1)} ml", display, flags=re.IGNORECASE)
    return display


def _analyze_axis(axis: str, text: str, axis_blocks: dict[str, str]) -> AxisAnalysis:
    candidates = _extract_body_after_trigger(text, axis)
    options: list[VariationOption] = []
    ignored = []
    seen = set()
    for raw, evidence in candidates:
        valid, reason = _valid_for_axis(axis, raw)
        cleaned = _base_option_name(raw)
        if not valid:
            ignored.append(f"{raw}: {reason}")
            continue
        display = _format_option(axis, cleaned)
        key = display.lower()
        if key in seen:
            continue
        seen.add(key)
        stock, stock_status = _stock_for_option(display, evidence, text)
        options.append(VariationOption(value=display, stock=stock, stock_status=stock_status, evidence=evidence[:160]))

    if axis in axis_blocks:
        return AxisAnalysis(
            axis=axis,
            should_create=False,
            blocked=True,
            block_scope="axis",
            block_reason=axis_blocks[axis],
            decision_reason=f"Não criar {axis}: {axis_blocks[axis]}.",
            options=options,
            ignored=ignored,
        )
    if len(options) >= 2:
        return AxisAnalysis(
            axis=axis,
            should_create=True,
            decision_reason=f"Criar {axis}: {len(options)} opções escolhíveis listadas.",
            options=options,
            ignored=ignored,
        )
    if len(options) == 1:
        reason = f"Não criar {axis}: apenas 1 opção listada; uma opção única não é variação."
    else:
        reason = f"Não criar {axis}: nenhuma lista clara de 2+ opções escolhíveis."
    return AxisAnalysis(axis=axis, should_create=False, decision_reason=reason, options=options, ignored=ignored)


def analyze_variations(description: str, title: str = "") -> VariationAnalyzeResponse:
    text = f"{title or ''}\n{description or ''}".strip()
    text = re.sub(r"<\s*(?:br\s*/?|/p|/div|/li)\s*>", "\n", text, flags=re.IGNORECASE)
    text = unescape(re.sub(r"<[^>]+>", " ", text))
    axis_blocks, blockers = _detect_blockers(text)
    axes = [_analyze_axis(axis, text, axis_blocks) for axis in ["Cor", "Tamanho", "Modelo", "Medida"]]
    should_any = any(a.should_create for a in axes)
    created = [a.axis for a in axes if a.should_create]
    summary = f"Criar variações em: {', '.join(created)}." if created else "Não criar variações com as regras atuais."
    return VariationAnalyzeResponse(ok=True, should_create_any=should_any, summary=summary, axes=axes, blockers=blockers)


@router.post("/analyze", response_model=VariationAnalyzeResponse)
async def variations_analyze(req: VariationAnalyzeRequest) -> VariationAnalyzeResponse:
    return analyze_variations(req.description, req.title)