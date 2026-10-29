"""Bling enrichment service.

After JohnDrop cadastros a product, JohnDrop automatically syncs it to Bling.
This service then ENRICHES the Bling product with:
  1. Short description (rewritten from JohnDrop raw description — SEO + readability)
  2. Exactly 8 bullet points (max 150 chars each)
  3. Best-matching Bling category (or creates one if none exists)

Rules for descriptions:
- No brand names (XLS, Kapbom, etc) or EAN/GTIN
- Only <b>bold</b> and hyphens (-) allowed
- Variations (cores/tamanhos/modelos) must be preserved & highlighted in short description
"""
import os
import re
import uuid
import json
import asyncio
from typing import Optional, List
from datetime import datetime, timezone

from emergentintegrations.llm.chat import LlmChat, UserMessage

import bling_service
from db import db
from robot_service import add_log


EMERGENT_LLM_KEY = os.environ.get("EMERGENT_LLM_KEY")
LLM_PROVIDER = "anthropic"
LLM_MODEL = "claude-haiku-4-5-20251001"

# Bling product sync may take a few seconds — retry finding the product
FIND_PRODUCT_MAX_ATTEMPTS = 18
FIND_PRODUCT_DELAY_S = 15

BLOCKED_BRAND_RE = re.compile(
    r"\b(XLS|Kapbom|Inova|Altomex|Eletromex|Hayamax|JONHDROP|Jonh Variedades|Variedades)\b",
    re.IGNORECASE,
)
EAN_RE = re.compile(r"\b\d{8,14}\b")


def _sanitize(text: str, preserve_newlines: bool = False) -> str:
    """Remove brand names + EAN sequences from any free text."""
    if not text:
        return ""
    text = BLOCKED_BRAND_RE.sub(" ", text)
    text = EAN_RE.sub(" ", text)
    if preserve_newlines:
        # Collapse spaces/tabs but keep newlines
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()
    return re.sub(r"\s+", " ", text).strip()


SHORT_DESC_SYSTEM = (
    "Você reformata descrições de produto do fornecedor JohnDrop para o Bling.\n"
    "REGRA DE OURO: PRESERVE o texto original do JohnDrop. Você é um REFORMATADOR, "
    "não um redator. Apenas:\n"
    "  (a) divide em parágrafos com \\n\\n\n"
    "  (b) aplica negrito <b>...</b> em rótulos de seção (ex: <b>Características:</b>)\n"
    "  (c) substitui bullets/asteriscos por hífen (- )\n"
    "PROIBIDO ALTERAR:\n"
    "  - Vocabulário (não troque sinônimos)\n"
    "  - Ordem das informações\n"
    "  - Detalhes técnicos (medidas, capacidade, materiais)\n"
    "  - Lista de cores/tamanhos/modelos disponíveis\n"
    "ÚNICAS REMOÇÕES PERMITIDAS:\n"
    "  1. Nomes de marca (XLS, Kapbom, Inova, Altomex, Eletromex, Aoshi, Lehmox, etc)\n"
    "  2. Códigos EAN/GTIN (sequências de 8-14 dígitos)\n"
    "PROIBIDO:\n"
    "  - Emojis, asteriscos, símbolos ° ™ ® (apenas <b>...</b> e hífen)\n"
    "  - Inventar características que não estão na descrição original\n"
    "  - Reescrever frases (apenas reformate o texto que já existe)\n"
    "  - Acrescentar slogans de marketing genéricos\n"
    "Se a descrição original já estiver bem escrita, copie-a quase literalmente, "
    "apenas dividindo em parágrafos com \\n\\n e aplicando negrito em rótulos.\n"
    "Responda APENAS o texto reformatado. Sem comentários."
)


BULLETS_SYSTEM = (
    "Você é um especialista em copywriting técnico para marketplaces. "
    "Gere EXATAMENTE 8 bullet points técnicos sobre o produto. "
    "REGRAS OBRIGATÓRIAS:\n"
    "1. EXATAMENTE 8 bullets — nem mais, nem menos.\n"
    "2. Cada bullet com MÁXIMO 150 caracteres.\n"
    "3. Cada bullet começa com hífen + espaço: '- '\n"
    "4. NUNCA inclua nomes de marca nem códigos EAN/GTIN.\n"
    "5. Permitido APENAS: negrito via <b>...</b> e hífen.\n"
    "   PROIBIDO: emojis, asteriscos, símbolos como ° ™ ®.\n"
    "6. Cada bullet deve destacar um benefício/característica DIFERENTE.\n"
    "7. Linguagem clara, direta, vendedora.\n"
    "Responda APENAS com os 8 bullets, um por linha. Sem cabeçalho, sem numeração, sem aspas."
)


CATEGORY_SYSTEM = (
    "Você é um especialista em categorização de produtos para o ERP Bling. "
    "Dada a descrição de um produto e uma lista de categorias disponíveis no Bling, "
    "escolha a categoria MAIS APROPRIADA. "
    "Responda APENAS com um JSON válido no formato:\n"
    '{\"category_id\": <id ou null>, \"category_name\": \"<nome se for criar nova>\", '
    '\"confidence\": \"high\"|\"medium\"|\"low\"}\n'
    "Use 'category_id' quando uma categoria existente couber bem (confidence=high ou medium). "
    "Use 'category_id: null' e 'category_name' com um nome curto/genérico se NENHUMA categoria existente couber. "
    "Categorias genéricas válidas: 'Eletrônicos', 'Beleza', 'Casa', 'Acessórios', 'Esporte', 'Brinquedos', 'Saúde'."
)


def _strip_emojis_and_special(text: str) -> str:
    """Strip emojis & forbidden characters, keep only letters, digits, punctuation, hyphen, <b> tags
    AND newline characters (for paragraph breaks)."""
    # Preserve <b>/</b> tags and newlines
    placeholder_open = "\x01BSTART\x01"
    placeholder_close = "\x01BEND\x01"
    placeholder_nl = "\x01NL\x01"
    text = text.replace("<b>", placeholder_open).replace("</b>", placeholder_close).replace("\n", placeholder_nl)
    text = re.sub(r"[^\w\s\-.,;:?!()\"\'áéíóúâêîôûãõàèìòùçÁÉÍÓÚÂÊÎÔÛÃÕÀÈÌÒÙÇ\x01A-Z]+", " ", text, flags=re.UNICODE)
    text = text.replace(placeholder_open, "<b>").replace(placeholder_close, "</b>").replace(placeholder_nl, "\n")
    # Collapse 3+ newlines to exactly 2 (paragraph break)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Collapse spaces but preserve newlines
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text


# Abbreviation map for common Portuguese color/size names → 2-letter code
VARIATION_ABBR = {
    "rosa": "RS", "pink": "PK", "azul": "AZ", "verde": "VD", "amarelo": "AM", "preto": "PR",
    "branco": "BR", "vermelho": "VM", "cinza": "CZ", "ciano": "CI", "roxo": "RX", "laranja": "LR",
    "marrom": "MR", "bege": "BG", "dourado": "DR", "prata": "PT", "vinho": "VH",
    "azul claro": "AC", "azul escuro": "AE", "rosa claro": "RC", "verde claro": "VC",
    "pequeno": "PQ", "medio": "MD", "grande": "GD", "extra grande": "XG",
    "p": "P", "m": "M", "g": "G", "gg": "GG", "pp": "PP", "xg": "XG", "xs": "XS",
}


def _variation_choice_blocked(raw_description: str) -> bool:
    """Fornecedor envia cor/modelo conforme estoque? Então NÃO é variação."""
    text = raw_description or ""
    patterns = [
        r"conforme\s+(?:a\s+)?disponibilidade\s+(?:do\s+|de\s+)?estoque",
        r"seguindo\s+(?:a\s+)?disponibilidade",
        r"de\s+acordo\s+com\s+(?:o\s+|a\s+)?(?:estoque|disponibilidade)",
        r"enviad[oa]s?\s+conforme\s+(?:a\s+)?(?:disponibilidade|estoque)",
        r"ser[aã]o\s+enviad[oa]s?\s+conforme\s+(?:a\s+)?(?:disponibilidade|estoque)",
        r"cor(?:es)?\s+(?:ser[aã]o\s+)?enviad[oa]s?\s+conforme",
        r"modelo(?:s)?\s+(?:ser[aã]o\s+)?enviad[oa]s?\s+conforme",
        r"n[aã]o\s+(?:é|e)\s+poss[ií]vel\s+escolher",
        r"sem\s+op[cç][aã]o\s+de\s+escolha",
        r"escolha\s+aleat[óo]ria",
        r"envio\s+aleat[óo]rio",
        r"cor(?:es)?\s+aleat[óo]ri[ao]s?",
        r"modelo(?:s)?\s+aleat[óo]ri[ao]s?",
        r"\bsortid[ao]s?\b",
        r"varia[cç][aã]o\s+sortida",
    ]
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def _is_sku_like_variation(value: str) -> bool:
    value = (value or "").strip()
    known_colors = {
        "preto", "branco", "rosa", "pink", "azul", "verde", "amarelo", "vermelho",
        "cinza", "ciano", "roxo", "lilás", "lilas", "laranja", "marrom", "bege",
        "dourado", "prata", "vinho", "castor", "caramelo",
    }
    color_terms = known_colors | {"claro", "clara", "escuro", "escura", "marinho", "bebê", "bebe", "neon", "fluorescente", "militar"}
    if value.lower() in known_colors:
        return False
    words = [w.lower() for w in re.split(r"\s+", value) if w.strip()]
    if words and all(w in color_terms for w in words):
        return False
    if re.fullmatch(r"\d{2,4}\s*[vV]", value):
        return False
    if re.fullmatch(r"\d+", value):
        return True
    if re.search(r"\d", value) and re.search(r"[A-Za-z]", value):
        return True
    if re.fullmatch(r"[A-Z]{2,}[-_ ]?[A-Z0-9]{2,}", value):
        return True
    if re.search(r"\b(?:SKU|REF|COD|C[ÓO]DIGO)\b", value, re.IGNORECASE):
        return True
    return False


def _extract_brand(raw_title: str, raw_description: str, image_inspection: Optional[dict] = None) -> str:
    text = f"{raw_title or ''}\n{raw_description or ''}"
    patterns = [
        r"^\s*marca\s*[:\-]\s*([^\n\r;.]{2,80})",
        r"^\s*fabricante\s*[:\-]\s*([^\n\r;.]{2,80})",
        r"\bmarca\s+(.+?)(?:\s+(?:categoria|classe|unidade|ean|ncm|estoque|informa[cç][õo]es)\b|[\n\r.;]|$)",
        r"\bmarca\s+([A-Za-zÀ-ÿ0-9&+ .'-]{2,40})",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE | re.MULTILINE)
        if m:
            brand = re.sub(r"\s+", " ", m.group(1)).strip(" -:.;")
            if brand and not re.search(r"(não|sem marca|generico|gen[eé]rico)", brand, re.IGNORECASE):
                return brand[:80]
    ai_brand = ((image_inspection or {}).get("brand") or "").strip()
    if ai_brand and ai_brand.lower() not in {"vazia", "none", "null", "generico", "genérico"}:
        return ai_brand[:80]
    return "Generico"


def _abbreviate_variation(name: str) -> str:
    """Generate 2-letter abbreviation for a variation name."""
    key = name.lower().strip()
    if key in VARIATION_ABBR:
        return VARIATION_ABBR[key]
    # Fallback: take first 2 consonants/letters uppercase
    letters = re.sub(r"[^A-Za-zÀ-ÿ]", "", name).upper()
    if len(letters) >= 2:
        return letters[0] + letters[-1] if len(letters) > 3 else letters[:2]
    return letters or "VA"


def _parse_variation_quantities(raw_description: str, variations: List[str]) -> dict:
    """Detect explicit per-variation quantities AND out-of-stock markers in the description.

    Supported formats (case-insensitive):
      - "Rosa: 5"     /  "Rosa - 5"
      - "Rosa (5)"    /  "Rosa (5 unidades)"
      - "5 Rosa"      /  "5 unidades de Rosa"
      - "Rosa (esgotado)" / "Rosa (sem estoque)" → returns 0
      - "Rosa - Esgotado"                        → returns 0

    Returns {variation_name: qty} only for the variations explicitly quantified
    or marked as out-of-stock. Variations NOT present in the dict should get the
    equal split of remaining stock.
    """
    out: dict = {}
    if not raw_description or not variations:
        return out
    text = raw_description
    unit_re = r"(?:un|und|unds|unid|unids|unidade?s?|pcs|peças?|pçs?)"
    for v in variations:
        v_re = re.escape(v)
        # Out-of-stock markers FIRST (force 0)
        oos_patterns = [
            rf"{v_re}\s*[\(\-:]?\s*esgotad[oa]?",
            rf"{v_re}\s*[\(\-:]?\s*sem\s+estoque",
            rf"{v_re}\s*[\(\-:]?\s*indispon[ií]ve[il]",
            rf"{v_re}\s*[\(\-:]?\s*0(?!\d)\s*{unit_re}?\s*\)?",
        ]
        is_oos = any(re.search(p, text, re.IGNORECASE) for p in oos_patterns)
        if is_oos:
            out[v] = 0
            continue

        patterns = [
            rf"{v_re}\s*[:\-–]\s*(\d{{1,4}})",
            rf"{v_re}\s*\(\s*(\d{{1,4}})\s*{unit_re}?\s*\)",
            rf"(\d{{1,4}})\s+{unit_re}?\s*(?:de\s+)?{v_re}\b",
        ]
        for pat in patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                try:
                    out[v] = int(m.group(1))
                    break
                except (TypeError, ValueError):
                    pass
    return out


_NON_VARIATION_WORDS = {
    "e", "ou", "etc", "...", "esgotado", "esgotada", "esgotados", "esgotadas",
    "indisponível", "indisponivel", "disponível", "disponivel",
    "sem estoque", "em estoque", "novo", "nova",
}
_STATUS_SUFFIX_RE = re.compile(
    r"[\s\-–:]*\b(esgotad[oa]s?|indispon[íi]ve\w*|sem\s+estoque|em\s+estoque|dispon[íi]ve\w*)\b\.?\s*$",
    re.IGNORECASE,
)


def _parse_variations(raw_description: str) -> List[str]:
    """Extract variation names from descriptions following strict TotyShop rules:

    1. Must contain the trigger word "Disponível" / "Disponíveis" together with
       "cores" / "tamanhos" / "modelos". Without "Disponível", NO variations are
       extracted (avoids descriptive text being mistaken for variations).
    2. If the description says "conforme disponibilidade do estoque" / "seguindo
       a disponibilidade" / "de acordo com o estoque" anywhere, the seller doesn't
       let the buyer choose → NO variations extracted.
    3. Variations are STRICT: only single-word color/size/model names. Multi-word
       phrases (> 3 words) or descriptive sentences are filtered out.
    """
    if not raw_description:
        return []

    if _variation_choice_blocked(raw_description):
        return []

    # GATE 1b: disclaimers ESPECÍFICOS por tipo — "cor única" só bloqueia
    # variações de COR; "tamanho único" só bloqueia TAMANHO; etc.
    # Um produto pode ter "tamanho único" para adultos MAS ter 5 cores.
    blocked_kinds: set = set()
    if re.search(r"\bcor\s+(?:[úu]nica|do\s+produto|fixa|principal)\b", raw_description, re.IGNORECASE):
        blocked_kinds.add("cores")
    if re.search(r"\btamanho\s+(?:[úu]nico|fixo|padr[ãa]o)\b", raw_description, re.IGNORECASE):
        blocked_kinds.add("tamanhos")
    if re.search(r"\bmodelo\s+(?:[úu]nico|fixo|padr[ãa]o)\b", raw_description, re.IGNORECASE):
        blocked_kinds.add("modelos")

    # GATE 2: localiza o GATILHO da lista de variações. Ordem = prioridade:
    # frases explícitas primeiro, cabeçalhos genéricos ("Cores:") depois,
    # singular por último (só vale com 2+ itens — regra >= 2 no final).
    trigger_patterns = [
        r"dispon[ií]ve[il]s?\s+(?:nas?\s+seguintes|nas?|nos?|em)?\s*(cores|tamanhos|modelos)\s*:?",
        r"(cores|tamanhos|modelos)\s+dispon[ií]ve[il]s?\s*:?",
        r"op[çc][õo]es?\s+de\s+(cores?|tamanhos?|modelos?)\s*:?",
        r"escolha\s+(?:entre\s+)?(?:[ao]s?\s+)?(cores?|tamanhos?|modelos?)\s*:?",
        r"vendid[oa]s?\s+(?:nas?|nos?|em)\s+(cores|tamanhos|modelos)\s*:?",
        r"varia[çc][õo]es(?:\s+dispon[ií]veis)?\s*:",
        r"^[ \t]*(cores|tamanhos|modelos)\s*:",
        r"dispon[ií]ve[il]s?\s+(?:nas?|nos?|em)\s*(cor|tamanho|modelo)\s*:?",
        r"^[ \t]*(cor|tamanho|modelo)\s*:",
    ]
    m = None
    kind = ""
    for pat in trigger_patterns:
        m = re.search(pat, raw_description, re.IGNORECASE | re.MULTILINE)
        if m:
            kind = (m.group(1) or "").lower() if m.groups() else ""
            break
    if not m:
        return []
    # Normaliza kind singular → plural para bater com blocked_kinds
    kind_normalized = {"cor": "cores", "tamanho": "tamanhos", "modelo": "modelos"}.get(kind, kind)
    if kind_normalized in blocked_kinds:
        return []

    # Extrai o corpo LINHA A LINHA a partir do gatilho. Suporta:
    #   - itens com linhas em branco ENTRE eles ("\n\n-Rosa Claro\n\n-Rosa Escuro")
    #   - itens sem marcador em linhas contíguas ("Preto\nRosa - Esgotado.")
    #   - itens inline ("Disponível nas cores: Azul, Verde, Vermelho")
    rest = raw_description[m.end():]
    lines = rest.split("\n")
    stop_line = re.compile(
        r"^(medidas?|dimens|peso|conte[úu]do|especifica|caracter[íi]st|garantia|"
        r"observa|informa|itens?\b|acompanha|inclui|obs\b|como\s+usar|modo\s+de)",
        re.IGNORECASE,
    )
    bullet_re = re.compile(r"^[-–—•*▪●✔→]+\s*(\S.*)$")
    item_lines: List[str] = []
    inline = lines[0].split(".")[0].lstrip(":").strip() if lines else ""
    if inline:
        item_lines.append(inline)
    blank_seen = False
    for line in lines[1:60]:
        stripped = line.strip()
        if not stripped:
            blank_seen = True
            continue
        bm = bullet_re.match(stripped)
        if bm:
            item_lines.append(bm.group(1).strip())
            blank_seen = False
            continue
        # Linha sem marcador: só é item se contígua, curta e sem cara de seção
        no_dot = stripped.rstrip(".").strip()
        if (blank_seen or ":" in no_dot or "." in no_dot
                or len(no_dot) > 30 or stop_line.match(no_dot)):
            break
        item_lines.append(no_dot)
    body = "\n".join(item_lines)
    body = re.sub(r"\b[A-Z]{2,}[-_][A-Z]{2,}\b", "", body)
    body = re.sub(r"\b[A-Z]{1,8}[-_ ]?\d{2,}[A-Z0-9-]*\b", "", body)
    if not body:
        return []

    # Split by hyphens, commas, semicolons, line breaks, AND coordinating conjunctions
    parts = re.split(r"\s*(?:[-,;\n]|\s+(?:e|ou)\s+)\s*", body, flags=re.IGNORECASE)
    out: List[str] = []
    for p in parts:
        p = p.strip(" -")
        if not p or len(p) > 30:
            continue
        # NOTE: we KEEP items marked as "(esgotado)" — variations with 0 stock should be
        # created in Bling with quantity=0 (per TotyShop manual). The status info is
        # extracted later by _parse_variation_quantities.
        # Remove parenthetical content (e.g. "(esgotado)" or "(5)") for the name itself
        p_clean = re.sub(r"\([^)]*\)", "", p).strip()
        # Remove sufixo de status ("Rosa Esgotado", "Azul: sem estoque") — o
        # status em si é extraído depois por _parse_variation_quantities.
        p_clean = _STATUS_SUFFIX_RE.sub("", p_clean).strip(" -–:.")
        if not p_clean or p_clean.lower() in _NON_VARIATION_WORDS:
            continue
        if _is_sku_like_variation(p_clean):
            continue
        if ":" in p_clean:
            continue
        # FILTER: descriptive phrases ("Ideal Para Setups Temáticos" has 4 words)
        # Allow up to 3 words to keep compound colors ("Cinza com preto",
        # "Verde escuro", "Azul claro"). The descriptive_starts filter below
        # still catches "Ideal Para X", "Compatível com X" etc.
        words = p_clean.split()
        if len(words) > 3:
            continue
        # FILTER: phrases that start with descriptive adjectives
        descriptive_starts = {
            "ideal", "para", "perfeito", "indicado", "recomendado", "compatível",
            "compatíve", "com", "sem", "voltado", "destinado",
        }
        if words and words[0].lower() in descriptive_starts:
            continue
        # Normalize case
        p_clean = " ".join(w.capitalize() for w in words)
        out.append(p_clean)
    seen = set()
    deduped = []
    for v in out:
        kl = v.lower()
        if kl not in seen:
            seen.add(kl)
            deduped.append(v)
    # If only ONE option was extracted, it's a single-color/size product — not a variation
    if len(deduped) <= 1:
        return []
    # Se o padrão original usava singular ("Disponível na cor"), só aceita
    # quando de fato há múltiplas opções listadas (o que a regra acima já
    # garante, pois exige >= 2). Ok, retorna.
    return deduped[:10]


async def _find_jonh_supplier_id() -> Optional[int]:
    """Find Bling supplier (contato) named JONH VARIEDADES. Cached after first lookup.
    Note: Bling's `pesquisa` param does NOT match multi-word queries verbatim, so we search
    by the unique single word "JONH" and filter the results client-side."""
    if _SUPPLIER_CACHE["id"]:
        return _SUPPLIER_CACHE["id"]
    try:
        resp = await bling_service.bling_request(
            "GET", "/contatos", params={"pesquisa": "JONH", "limite": 20}
        )
        if resp.status_code >= 400:
            return None
        items = (resp.json() or {}).get("data") or []
        for it in items:
            nome = (it.get("nome") or "").upper().strip()
            if "JONH" in nome and "VARIEDADES" in nome:
                _SUPPLIER_CACHE["id"] = it.get("id")
                _SUPPLIER_CACHE["name"] = it.get("nome")
                return _SUPPLIER_CACHE["id"]
    except Exception as e:
        await add_log("warning", f"Bling: falha ao buscar fornecedor JONH: {e}")
    return None


async def _llm_call(system: str, user_prompt: str) -> str:
    if not EMERGENT_LLM_KEY:
        raise RuntimeError("EMERGENT_LLM_KEY não configurada")
    chat = LlmChat(
        api_key=EMERGENT_LLM_KEY,
        session_id=f"bling-enrich-{uuid.uuid4()}",
        system_message=system,
    ).with_model(LLM_PROVIDER, LLM_MODEL)
    response = await chat.send_message(UserMessage(text=user_prompt))
    return str(response).strip().strip('"').strip("'")


async def generate_short_description(raw_title: str, raw_description: str) -> str:
    user = (
        f"Título limpo: {raw_title}\n"
        f"Descrição original (do fornecedor):\n{raw_description or '(sem descrição original)'}\n\n"
        "Gere a descrição curta seguindo TODAS as regras do sistema. "
        "LEMBRE: separe os 3 a 5 parágrafos com duas quebras de linha (uma linha em branco entre eles)."
    )
    text = await _llm_call(SHORT_DESC_SYSTEM, user)
    text = _sanitize(text, preserve_newlines=True)
    text = _strip_emojis_and_special(text)
    return text[:2000]


async def generate_bullet_points(raw_title: str, raw_description: str) -> List[str]:
    user = (
        f"Título: {raw_title}\n"
        f"Descrição original: {raw_description or '(sem descrição)'}\n\n"
        "Gere EXATAMENTE 8 bullets."
    )
    raw = await _llm_call(BULLETS_SYSTEM, user)
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    # Normalize: ensure each line starts with "- " and ≤150 chars
    cleaned: List[str] = []
    for ln in lines:
        ln = ln.lstrip("•*·").strip()
        if not ln.startswith("-"):
            ln = "- " + ln
        ln = _sanitize(ln)
        ln = _strip_emojis_and_special(ln)
        if len(ln) > 150:
            ln = ln[:150].rstrip()
        cleaned.append(ln)
    # Pad or truncate to exactly 8
    while len(cleaned) < 8:
        cleaned.append("- Produto de qualidade pronto para entrega rápida")
    return cleaned[:8]


async def _list_bling_categories() -> List[dict]:
    """Fetch all product categories from Bling. Returns list of {id, descricao}."""
    cats: List[dict] = []
    pagina = 1
    while pagina < 20:
        resp = await bling_service.bling_request("GET", "/categorias/produtos", params={"pagina": pagina, "limite": 100})
        if resp.status_code >= 400:
            break
        body = resp.json()
        items = body.get("data") or []
        if not items:
            break
        for it in items:
            cats.append({"id": it.get("id"), "descricao": it.get("descricao", "")})
        if len(items) < 100:
            break
        pagina += 1
    return cats


async def _create_bling_category(name: str) -> Optional[int]:
    """Create a new product category in Bling. Returns new id or None."""
    resp = await bling_service.bling_request(
        "POST", "/categorias/produtos", json={"descricao": name}
    )
    if resp.status_code >= 400:
        await add_log("warning", f"Falha ao criar categoria '{name}' no Bling: {resp.status_code}")
        return None
    try:
        body = resp.json()
        return (body.get("data") or {}).get("id")
    except Exception:
        return None


async def pick_or_create_category(raw_title: str, raw_description: str) -> Optional[int]:
    """Use LLM to pick best Bling category from EXISTING ones; never create new categories.

    Per TotyShop manual: "É proibida a criação desordenada de novas categorias pela IA.
    O robô deve buscar termos correspondentes que já existam criados no Bling."
    """
    cats = await _list_bling_categories()
    cat_list = "\n".join(f"- id={c['id']}: {c['descricao']}" for c in cats[:150])
    user = (
        f"Produto: {raw_title}\n"
        f"Descrição: {(raw_description or '')[:300]}\n\n"
        f"Categorias disponíveis no Bling:\n{cat_list or '(nenhuma)'}\n\n"
        f"IMPORTANTE: você só pode escolher entre as categorias listadas acima. "
        f"NUNCA invente uma nova. Se nenhuma servir, responda category_id=null."
    )
    raw = await _llm_call(CATEGORY_SYSTEM, user)
    m = re.search(r"\{[^{}]*\}", raw, re.DOTALL)
    json_str = m.group(0) if m else raw
    try:
        data = json.loads(json_str)
        cid = data.get("category_id")
        if cid:
            return int(cid)
    except Exception:
        await add_log("warning", f"Categoria: LLM retornou inválido — fallback keyword. Raw: {raw[:120]}")

    # Fallback keyword match against EXISTING categories only
    title_lower = (raw_title or "").lower()
    keyword_map = [
        ("Acessorios para Celular", ["controle gamer celular", "joystick celular", "gamepad celular", "manete celular"]),
        ("Pendrive", ["pendrive", "flash drive", "chaveiro 64gb", "chaveiro 32gb"]),
        ("Smartwatches", ["smartwatch", "smart watch"]),
        ("Relógios Digitais", ["relógio digital", "relogio digital"]),
        ("Câmeras de Segurança", ["câmera segurança", "camera seguranca", "babá eletrônica", "wifi 360"]),
        ("Soundbar Bluetooth", ["soundbar", "sound bar"]),
        ("Caixas de Som Bluetooth", ["caixa som", "caixa de som", "speaker bluetooth"]),
        ("Fones Bluetooth e TWS", ["fone bluetooth", "tws", "fone tws", "earbuds"]),
        ("Fones de Ouvido com Fio", ["fone ouvido", "fone intra"]),
        ("Headphone e Headset Bluetooth", ["headphone", "headset"]),
        ("Cabos USB-C (Tipo-C)", ["usb-c", "tipo-c", "type-c"]),
        ("Cabos V8 / Micro USB", ["micro usb", "v8", "cabo v8"]),
        ("Cabos Lightning / iOS", ["lightning", "ios cable"]),
        ("Carregadores de Parede Turbo", ["carregador parede", "carregador turbo"]),
        ("Carregadores Veiculares", ["carregador veicular", "carregador carro"]),
        ("Power Banks", ["power bank", "powerbank", "carregador portatil"]),
        ("Suportes Veiculares para Celular", ["suporte veicular", "suporte carro"]),
        ("Suportes para Celular", ["suporte celular", "suporte tablet"]),
        ("Controles Remotos Universais", ["controle remoto", "controle universal"]),
        ("Controles e Gamepads", ["gamepad", "controle gamer", "joystick"]),
        ("Mouse Sem Fio e Gamer", ["mouse"]),
        ("Teclados Bluetooth e Gamer", ["teclado"]),
        ("Antenas Digitais", ["antena"]),
        ("Drones e Acessórios", ["drone"]),
        ("Lanternas Táticas e Portáteis", ["lanterna"]),
        ("Caneca Copos e Garrafas", ["caneca", "copo térmico", "garrafa térmica"]),
        ("Camiseta", ["camiseta"]),
        ("Aparadores de Pelos", ["aparador", "depilador"]),
        ("Máquinas de Cortar Cabelo e Barba", ["maquina cortar", "máquina cortar", "barbeador", "cortador cabelo"]),
        ("Calculadoras e Papelaria", ["calculadora", "papelaria"]),
        ("Acessórios para Bicicleta e Ciclismo", ["bicicleta", "ciclismo"]),
        ("Eletrônicos", ["bluetooth", "wifi", "wireless", "led", "lcd", "adaptador", "stylus", "caneta touch"]),
        ("Casa e Decoração", ["organizador", "caixa porta"]),
        ("Beleza e Cuidado Pessoal", ["peeling", "ultrassônico", "cravos", "acne", "cabelo"]),
    ]
    for cat_name, kws in keyword_map:
        if any(k in title_lower for k in kws):
            existing = next((c for c in cats if (c.get("descricao") or "").lower() == cat_name.lower()), None)
            if existing:
                await add_log("info", f"Categoria (fallback): {existing['descricao']} (id={existing['id']})")
                return existing["id"]
            existing = next((c for c in cats if cat_name.lower() in (c.get("descricao") or "").lower()), None)
            if existing:
                return existing["id"]
    await add_log("info", "Nenhuma categoria existente combinou — produto ficará sem categoria (regra do manual).")
    return None


async def find_bling_product_by_sku(sku: str) -> Optional[dict]:
    """Find a Bling product by codigo (SKU). Retries to wait for JohnDrop→Bling sync."""
    for attempt in range(FIND_PRODUCT_MAX_ATTEMPTS):
        resp = await bling_service.bling_request("GET", "/produtos", params={"codigo": sku, "limite": 5})
        if resp.status_code < 400:
            body = resp.json()
            items = body.get("data") or []
            for it in items:
                if (it.get("codigo") or "").strip().upper() == sku.upper():
                    return it
        if attempt < FIND_PRODUCT_MAX_ATTEMPTS - 1:
            await asyncio.sleep(FIND_PRODUCT_DELAY_S)
    return None


_SUPPLIER_CACHE: dict = {"id": None, "name": "JONH VARIEDADES"}


def _core_patch_already_applied(current: Optional[dict], payload: dict) -> bool:
    """True quando os campos centrais do projeto já estão no produto.

    Isso evita PATCH redundante e contorna 504 do Bling em produtos que já
    estavam enriquecidos e só precisam completar fornecedor/multiloja.
    """
    current = current or {}
    marca = (current.get("marca") or "").strip().lower()
    desired_brand = (payload.get("marca") or "Generico").strip().lower()
    if marca != desired_brand:
        return False
    if str(current.get("tipoProducao") or "").strip().upper() != "T":
        return False
    if int(current.get("condicao") or 0) != 1:
        return False
    if (current.get("gtin") or "") != "":
        return False
    if (current.get("gtinEmbalagem") or "") != "":
        return False
    if payload.get("descricaoCurta") and not (current.get("descricaoCurta") or "").strip():
        return False
    if payload.get("descricaoComplementar") and not (current.get("descricaoComplementar") or "").strip():
        return False
    desired_cat = ((payload.get("categoria") or {}).get("id") if payload.get("categoria") else None)
    current_cat = ((current.get("categoria") or {}).get("id") if current.get("categoria") else None)
    if desired_cat and current_cat != desired_cat:
        return False
    return True


async def update_bling_product(
    product_id: int,
    current: dict,
    payload: dict,
    johndrop_id: Optional[str] = None,
    cost: Optional[float] = None,
    variations: Optional[List[str]] = None,
    images: Optional[list] = None,
    brand: Optional[str] = None,
) -> bool:
    """PATCH the Bling product, sending ONLY the 7 fields the TotyShop manual asks
    us to change. Every other field (nome, código, preço, peso, dimensões, imagens,
    estoque, etc.) stays EXACTLY as it came from JohnDrop — no defaults, no zeroing.

    Fields we touch:
      1. descricaoCurta (sanitized + bullets)
      2. descricaoComplementar (8 bullets)
      3. marca = marca real quando identificada; senão "Generico"
      4. condicao = 1 (Novo)
      5. tipoProducao = "T" (Terceiros)
      6. gtin = ""
      7. gtinEmbalagem = ""
      (+ categoria when LLM matched one, + fornecedor via separate endpoint)
    """
    parent_name = current.get("nome") or ""

    # Build a STRICTLY MINIMAL PATCH — never include nome, código, preço, peso,
    # dimensões, imagens, estoque, formato, etc.
    patch_payload: dict = {
        "marca": (brand or "Generico")[:80],
        "condicao": 1,
        "tipoProducao": "T",
        "gtin": "",
        "gtinEmbalagem": "",
    }
    if payload.get("descricaoCurta"):
        patch_payload["descricaoCurta"] = payload["descricaoCurta"]
    if payload.get("descricaoComplementar"):
        patch_payload["descricaoComplementar"] = payload["descricaoComplementar"]
    if payload.get("categoria"):
        patch_payload["categoria"] = payload["categoria"]

    # IMAGENS: API v3 do Bling NÃO permite upload de imagens via PATCH ou PUT
    # em produtos existentes (testado e confirmado: status 200 mas Bling
    # silentemente ignora). Imagens chegam exclusivamente via sync JohnDrop→Bling
    # (que pode demorar de segundos a minutos). Nossa lógica em
    # _wait_for_johndrop_sync já aguarda isso. Se sync não completar dentro do
    # tempo limite, o produto fica sem imagens — único workaround é o usuário
    # fazer upload manual no Bling Dashboard.
    _ = images  # kept for API signature compatibility

    # Fornecedor + multiloja são aplicados em bling_multistore.apply (pós-enrich)
    _ = (parent_name, johndrop_id, cost)

    if _core_patch_already_applied(current, patch_payload):
        await add_log("info", f"Bling {product_id}: campos principais já estavam corretos — PATCH pulado")
        return True

    # Send PATCH — this is parcial, never overwrites unspecified fields
    for attempt in range(2):
        resp = await bling_service.bling_request(
            "PATCH", f"/produtos/{product_id}", json=patch_payload,
        )
        if resp.status_code < 400:
            return True

        latest = await _fetch_bling_product_full(product_id)
        if _core_patch_already_applied(latest, patch_payload):
            await add_log(
                "warning",
                f"Bling {product_id}: PATCH retornou HTTP {resp.status_code}, mas os campos ficaram corretos no produto",
            )
            return True

        if resp.status_code in (502, 503, 504) and attempt == 0:
            await add_log(
                "warning",
                f"Bling {product_id}: HTTP {resp.status_code} no PATCH — tentando novamente",
            )
            await asyncio.sleep(2)
            continue

        await add_log("warning", f"Bling {product_id}: HTTP {resp.status_code} — {resp.text[:800]}")
        return False

    return False


async def _fetch_bling_product_full(product_id: int) -> Optional[dict]:
    resp = await bling_service.bling_request("GET", f"/produtos/{product_id}")
    if resp.status_code >= 400:
        return None
    body = resp.json()
    return body.get("data")


async def apply_supplier_and_stores(product_id: int, sku: str, product: Optional[dict],
                                    johndrop_id: Optional[str], cost: Optional[float]) -> dict:
    """Resolve o ID JohnDrop (cache 'Meus Produtos') e aplica fornecedor + multiloja."""
    import bling_multistore
    import johndrop_products
    try:
        if not johndrop_id:
            johndrop_id = await johndrop_products.resolve_johndrop_id(sku)
        if johndrop_id:
            await db.product_raw.update_one(
                {"sku": sku}, {"$set": {"johndrop_id": str(johndrop_id)}}, upsert=False,
            )
            await johndrop_products.clear_pending(sku)
        else:
            await johndrop_products.mark_pending(sku, product_id)
        product = product or await _fetch_bling_product_full(product_id) or {}
        if cost is None:
            cost = product.get("precoCusto") or None
        return await bling_multistore.apply(product_id, sku, product, johndrop_id, cost)
    except Exception as e:
        await add_log("warning", f"Fornecedor/Multiloja falhou para {sku}: {e}")
        return {"ok": False, "johndrop_id": johndrop_id, "supplier": f"error: {e}", "stores": {}}


async def _ensure_variations_from_raw(
    product_id: int,
    full: dict,
    raw_description: str,
    images: Optional[list],
    sku: str,
    image_inspection: Optional[dict] = None,
) -> tuple[list[str], int]:
    if _variation_choice_blocked(raw_description):
        await add_log("info", f"Variações bloqueadas para {sku}: fornecedor informa envio conforme estoque/disponibilidade")
        return [], 0
    variations = _parse_variations(raw_description)
    if not variations and image_inspection and image_inspection.get("ok"):
        colors = image_inspection.get("visible_colors") or []
        if (image_inspection.get("variation_allowed_from_image")
                and image_inspection.get("confidence") in {"high", "medium"}
                and len(colors) >= 2):
            variations = colors[:10]
            await add_log("info", f"Variações sugeridas por imagem para {sku}: {', '.join(variations)}")
    elif variations and image_inspection and image_inspection.get("ok"):
        visible_colors = {str(v).lower(): v for v in (image_inspection.get("visible_colors") or [])}
        if visible_colors:
            keep = [v for v in variations if v.lower() in visible_colors]
            if len(keep) >= 2 and len(keep) < len(variations):
                await add_log("info", f"Variações ajustadas pela imagem para {sku}: {', '.join(keep)}")
                variations = keep
    if variations:
        await add_log("info", f"Variações detectadas para {sku}: {', '.join(variations)}")
    variations_created = 0
    if variations:
        try:
            import bling_variations
            latest = await _fetch_bling_product_full(product_id) or full
            explicit_qty = _parse_variation_quantities(raw_description, variations)
            if explicit_qty:
                await add_log("info", f"Quantidades específicas detectadas: {explicit_qty}")
            result = await bling_variations.create_variations(
                product_id,
                latest,
                variations,
                total_stock=0,
                parent_images=images,
                explicit_quantities=explicit_qty or None,
            )
            variations_created = result.get("created", 0)
        except Exception as e:
            await add_log("warning", f"Variações pós-enrich falharam para {sku}: {e}")
    return variations, variations_created


async def _save_log(sku: str, status: str, message: str, **fields) -> None:
    doc = {
        "id": str(uuid.uuid4()),
        "sku": sku,
        "status": status,
        "message": message,
        "created_at": datetime.now(timezone.utc).isoformat(),
        **fields,
    }
    await db.bling_enrichment_logs.insert_one(doc)


async def _upsert_enriched_cache(product_id: int, sku: str) -> None:
    """Cache product metadata after successful enrichment so /ad/products is fast.

    Without this cache, listing enriched products requires GET /produtos/{id}
    for each item (N+1 queries against Bling). With the cache, the listing
    becomes a single MongoDB query.
    """
    try:
        full = await _fetch_bling_product_full(product_id)
        if not full:
            return
        # Skip variation children — only cache parents/simples
        if (full.get("produtoPai") or {}).get("id"):
            return
        nome = (full.get("nome") or "").strip()
        if re.search(r"\b(Cor|Tamanho|Modelo|Voltagem):", nome):
            return

        img_url = ""
        midia = full.get("midia") or {}
        imgs = midia.get("imagens") or {}
        for img in (imgs.get("internas") or []):
            link = img.get("link") or img.get("linkMiniatura") or ""
            if link:
                img_url = link
                break
        if not img_url:
            for img in (imgs.get("externas") or []):
                link = img.get("link") or ""
                if link:
                    img_url = link
                    break

        await db.bling_enriched_cache.update_one(
            {"product_id": product_id},
            {"$set": {
                "product_id": product_id,
                "sku": (full.get("codigo") or sku or "").strip(),
                "nome": nome,
                "preco": full.get("preco") or 0,
                "image_url": img_url,
                "descricao_curta": (full.get("descricaoCurta") or "")[:200],
                "marca": full.get("marca") or "",
                "enriched_at": datetime.now(timezone.utc).isoformat(),
            }},
            upsert=True,
        )
    except Exception as e:
        await add_log("info", f"Cache enriched falhou para pid={product_id}: {e}")


async def _wait_for_johndrop_sync(
    product_id: int, sku: str,
    max_attempts: int = 20, delay_s: float = 15.0,
) -> dict:
    """Wait until JohnDrop finishes syncing the product into Bling.

    "Done syncing" = the product has either:
      • estoque saldoVirtualTotal > 0  (stock arrived), OR
      • at least 1 image in midia.imagens.internas/externas  (images arrived)

    Either signal means JohnDrop's async sync has reached this product and
    it's safe to convert to formato=V (which zeros simple stock) and to PATCH
    images onto variation children.

    Default budget: 12 × 15s = 180s (3 minutes), enough for most syncs.
    Returns the latest full product dict regardless of timeout.
    """
    import asyncio as _asyncio

    async def _read_full() -> Optional[dict]:
        try:
            r = await bling_service.bling_request("GET", f"/produtos/{product_id}")
            if r.status_code >= 400:
                return None
            return (r.json() or {}).get("data") or None
        except Exception:
            return None

    async def _read_saldo() -> int:
        try:
            r = await bling_service.bling_request(
                "GET", "/estoques/saldos", params={"idsProdutos[]": product_id},
            )
            if r.status_code >= 400:
                return 0
            rows = (r.json() or {}).get("data") or []
            if not rows:
                return 0
            v = rows[0].get("saldoVirtualTotal") or rows[0].get("saldoFisicoTotal") or 0
            return int(v) if v else 0
        except Exception:
            return 0

    def _img_count(p: Optional[dict]) -> int:
        if not p:
            return 0
        imgs = (p.get("midia") or {}).get("imagens") or {}
        return len(imgs.get("internas") or []) + len(imgs.get("externas") or [])

    # First read — many products already have both ready when we get here
    full = await _read_full()
    saldo = await _read_saldo()
    imgs = _img_count(full)
    if saldo > 0 or imgs > 0:
        await add_log(
            "info",
            f"Sync JohnDrop→Bling completo para {sku}: estoque={saldo}, imagens={imgs}",
        )
        return full or {}

    # Poll loop
    for attempt in range(1, max_attempts + 1):
        await add_log(
            "info",
            f"Aguardando sync JohnDrop→Bling de {sku} "
            f"(tentativa {attempt}/{max_attempts}, espera {delay_s:.0f}s) — "
            f"estoque={saldo}, imagens={imgs}",
        )
        await _asyncio.sleep(delay_s)
        full = await _read_full() or full
        saldo = await _read_saldo()
        imgs = _img_count(full)
        if saldo > 0 or imgs > 0:
            await add_log(
                "success",
                f"Sync JohnDrop→Bling completou para {sku} após {attempt * delay_s:.0f}s: "
                f"estoque={saldo}, imagens={imgs}",
            )
            return full or {}

    await add_log(
        "warning",
        f"Sync JohnDrop→Bling NÃO completou para {sku} após "
        f"{max_attempts * delay_s:.0f}s (estoque={saldo}, imagens={imgs}). "
        "PRÓXIMO PASSO: aguarde 5-10 min e rode 'Enriquecer em Lote' selecionando "
        f"o {sku} novamente — quando o JohnDrop terminar o sync, vai funcionar.",
    )
    return full or {}


async def enrich_product_by_sku(
    sku: str,
    raw_title: str,
    raw_description: str = "",
    johndrop_id: Optional[str] = None,
    cost: Optional[float] = None,
    images: Optional[list] = None,
) -> dict:
    """Main enrichment flow. Idempotent — finds product, enriches it, logs result."""
    sku = (sku or "").strip()
    if not sku:
        return {"ok": False, "reason": "sku vazio"}

    # Persist the raw_description AT THE START so bulk re-enrichment can recover it
    # later (Bling stores enriched HTML in descricaoCurta — the original variation
    # text from JohnDrop ends up lost otherwise). We upsert by SKU so subsequent
    # runs don't duplicate the record.
    if raw_description and len(raw_description) > 30:
        try:
            await db.product_raw.update_one(
                {"sku": sku},
                {"$set": {
                    "sku": sku,
                    "raw_title": raw_title,
                    "raw_description": raw_description,
                    "johndrop_id": johndrop_id,
                    "cost": cost,
                    "images": images,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }},
                upsert=True,
            )
        except Exception as e:
            await add_log("warning", f"Falhou ao persistir raw para {sku}: {e}")

    # If caller passed empty raw_description (typical of bulk re-enrich after a
    # restart), try to load the persisted version from Mongo.
    if not raw_description or len(raw_description) < 30:
        try:
            doc = await db.product_raw.find_one({"sku": sku})
            if doc:
                raw_description = doc.get("raw_description") or raw_description
                johndrop_id = johndrop_id or doc.get("johndrop_id")
                cost = cost if cost is not None else doc.get("cost")
                if not images:
                    images = doc.get("images")
                if raw_description:
                    await add_log("info", f"Bling: raw recuperado do Mongo para {sku} ({len(raw_description)} chars)")
        except Exception:
            pass

    # Track for live dashboard
    try:
        from enrichment_tracker import track as _track
        _track(sku, "queued", title=raw_title[:80])
    except Exception:
        _track = lambda *a, **k: None  # noqa: E731

    await add_log("info", f"Bling: iniciando enriquecimento para SKU {sku}")

    try:
        product = await find_bling_product_by_sku(sku)
    except Exception as e:
        await add_log("error", f"Bling: erro ao buscar produto {sku}: {e}")
        await _save_log(sku, "error", f"busca falhou: {e}")
        _track(sku, "failed", error=f"busca: {e}")
        return {"ok": False, "reason": str(e)}

    if not product:
        msg = f"Produto {sku} não encontrado no Bling após {FIND_PRODUCT_MAX_ATTEMPTS} tentativas (~{FIND_PRODUCT_MAX_ATTEMPTS * FIND_PRODUCT_DELAY_S}s)"
        await add_log("warning", msg)
        await _save_log(sku, "not_found", msg)
        _track(sku, "failed", error="not_found")
        return {"ok": False, "reason": "not_found"}

    product_id = product.get("id")
    _track(sku, "waiting_sync", product_id=product_id)

    # Wait for JohnDrop async sync to bring in stock + images.
    full_after_sync = await _wait_for_johndrop_sync(product_id, sku)
    bling_imgs = (full_after_sync.get("midia") or {}).get("imagens") or {}
    bling_internal = [(i.get("link") or "") for i in (bling_imgs.get("internas") or [])]
    bling_external = [(i.get("link") or "") for i in (bling_imgs.get("externas") or [])]
    bling_urls = [u for u in (bling_internal + bling_external) if u]
    if bling_urls:
        images = bling_urls
    sync_saldo = (full_after_sync.get("estoque") or {}).get("saldoVirtualTotal") or 0
    _track(sku, "enriching", product_id=product_id,
           saldo=int(sync_saldo) if sync_saldo else 0,
           imagens=len(bling_urls))

    image_inspection = None
    if images:
        try:
            from product_ai_inspector import inspect_product_images
            image_inspection = await inspect_product_images(raw_title, raw_description, images)
            if image_inspection.get("ok"):
                await add_log("info", f"Imagem analisada para {sku}: cores={image_inspection.get('visible_colors')}, marca={image_inspection.get('brand') or '—'}")
                await db.product_raw.update_one(
                    {"sku": sku},
                    {"$set": {"image_inspection": image_inspection, "updated_at": datetime.now(timezone.utc).isoformat()}},
                    upsert=True,
                )
        except Exception as e:
            await add_log("warning", f"Análise de imagem falhou para {sku}: {str(e)[:120]}")
    brand = _extract_brand(raw_title, raw_description, image_inspection)

    llm_failed = False
    llm_error = None
    try:
        short_desc, bullets, category_id = await asyncio.gather(
            generate_short_description(raw_title, raw_description),
            generate_bullet_points(raw_title, raw_description),
            pick_or_create_category(raw_title, raw_description),
        )
    except Exception as e:
        # LLM falhou (saldo esgotado, rate limit, etc). Em vez de abortar tudo,
        # aplica APENAS os campos que não dependem de LLM (marca, condição,
        # tipoProducao, fornecedor, variações) — assim o produto não fica com
        # dados errados de origem (Kapbom / Própria / Não Especificado).
        llm_failed = True
        llm_error = str(e)[:200]
        await add_log("error",
                      f"Bling: LLM falhou para {sku} — aplicando só metadados "
                      f"(marca/condição/produção/fornecedor). Erro: {llm_error}")
        short_desc, bullets, category_id = "", [], None

    # Bling renders HTML in description fields — convert newlines to <br>
    short_desc_html = short_desc.replace("\n\n", "<br><br>").replace("\n", "<br>") if short_desc else ""
    complementar_html = "<br>".join(bullets) if bullets else ""
    payload: dict = {}
    if short_desc_html:
        payload["descricaoCurta"] = short_desc_html
    if complementar_html:
        payload["descricaoComplementar"] = complementar_html
    if category_id:
        payload["categoria"] = {"id": category_id}

    try:
        # Use the post-sync full product instead of an extra GET (the wait
        # already returned the latest version).
        full = full_after_sync or await _fetch_bling_product_full(product_id) or product
        ok = await update_bling_product(
            product_id, full, payload,
            johndrop_id=johndrop_id, cost=cost, variations=None,
            images=images, brand=brand,
        )
    except Exception as e:
        await add_log("error", f"Bling: PUT falhou para {sku}: {e}")
        await _save_log(sku, "error", f"PUT: {e}", product_id=product_id)
        _track(sku, "failed", error=f"PUT: {e}")
        return {"ok": False, "reason": str(e)}

    if ok:
        status_msg = "enriquecido (parcial: LLM falhou)" if llm_failed else "enriquecido"
        await add_log(
            "warning" if llm_failed else "success",
            f"Bling {status_msg}: {sku} (cat={category_id})",
        )
        # Marca no enrich_pending que este produto precisa retry LLM depois
        if llm_failed:
            try:
                from db import db as _db
                await _db.enrich_pending.update_one(
                    {"sku": sku},
                    {"$set": {"needs_llm_retry": True, "llm_last_error": llm_error}},
                )
            except Exception:
                pass
        # Cache for fast /ad/products listing
        await _upsert_enriched_cache(product_id, sku)
        variations, variations_created = await _ensure_variations_from_raw(
            product_id, full, raw_description, images, sku, image_inspection=image_inspection,
        )
        _track(sku, "done", product_id=product_id,
               variations_detected=len(variations) if variations else 0,
               variations_created=variations_created)
        # AFTER everything: fornecedor (JONH VARIEDADES + ID JohnDrop) e multiloja.
        multistore = await apply_supplier_and_stores(product_id, sku, full, johndrop_id, cost)
        await _save_log(
            sku, "success", "enriquecido",
            product_id=product_id,
            short_description=short_desc,
            bullets=bullets,
            category_id=category_id,
            johndrop_id=multistore.get("johndrop_id") or johndrop_id,
            cost=cost,
            variations=variations,
            brand=brand,
            supplier=multistore.get("supplier"),
            stores=multistore.get("stores"),
        )
        return {
            "ok": True,
            "product_id": product_id,
            "category_id": category_id,
            "variations_detected": len(variations) if variations else 0,
            "variations_created": variations_created,
            "johndrop_id": multistore.get("johndrop_id"),
            "supplier": multistore.get("supplier"),
            "stores": multistore.get("stores"),
        }

    await add_log("warning", f"Bling: PUT retornou erro para {sku}")
    multistore = await apply_supplier_and_stores(product_id, sku, full_after_sync or product, johndrop_id, cost)
    await _save_log(
        sku,
        "error",
        "PUT retornou status >= 400",
        product_id=product_id,
        johndrop_id=multistore.get("johndrop_id"),
        supplier=multistore.get("supplier"),
        stores=multistore.get("stores"),
    )
    _track(sku, "failed", error="put_failed")
    return {
        "ok": False,
        "reason": "put_failed",
        "johndrop_id": multistore.get("johndrop_id"),
        "supplier": multistore.get("supplier"),
        "stores": multistore.get("stores"),
    }


async def complete_existing_product(product_id: int, sku: str, full: dict) -> dict:
    """Completa (SEM IA) um produto que já tem descrição/bullets: metadados,
    variações, fornecedor JONH e multiloja. Idempotente."""
    raw_doc = await db.product_raw.find_one({"sku": sku}) or {}
    raw_description = raw_doc.get("raw_description") or ""
    johndrop_id = raw_doc.get("johndrop_id")
    cost = raw_doc.get("cost")
    imgs = (full.get("midia") or {}).get("imagens") or {}
    images = [i.get("link") for i in (imgs.get("internas") or []) + (imgs.get("externas") or []) if i.get("link")]
    image_inspection = raw_doc.get("image_inspection") or None
    brand = _extract_brand(full.get("nome") or sku, raw_description, image_inspection)
    try:
        ok = await update_bling_product(product_id, full, {}, johndrop_id=johndrop_id, cost=cost, variations=None, images=images, brand=brand)
    except Exception as e:
        await add_log("error", f"Bling: completar {sku} falhou no PATCH: {e}")
        return {"ok": False, "reason": f"PATCH: {str(e)[:120]}", "skipped_llm": True}
    variations, variations_created = await _ensure_variations_from_raw(product_id, full, raw_description, images, sku, image_inspection=image_inspection)
    multistore = await apply_supplier_and_stores(product_id, sku, full, johndrop_id, cost)
    await _upsert_enriched_cache(product_id, sku)
    await _save_log(
        sku, "success" if ok else "error", "completado sem IA (conteúdo já existia)",
        product_id=product_id, johndrop_id=multistore.get("johndrop_id") or johndrop_id,
        variations=variations, supplier=multistore.get("supplier"), stores=multistore.get("stores"),
    )
    return {
        "ok": ok,
        "reason": None if ok else "patch_failed",
        "product_id": product_id,
        "variations_detected": len(variations) if variations else 0,
        "variations_created": variations_created,
        "johndrop_id": multistore.get("johndrop_id"),
        "supplier": multistore.get("supplier"),
        "stores": multistore.get("stores"),
        "skipped_llm": True,
    }


async def get_enrichment_logs(limit: int = 100) -> list:
    cur = db.bling_enrichment_logs.find({}, {"_id": 0}).sort("created_at", -1).limit(limit)
    return await cur.to_list(limit)


async def get_enrichment_stats() -> dict:
    total = await db.bling_enrichment_logs.count_documents({})
    success = await db.bling_enrichment_logs.count_documents({"status": "success"})
    errors = await db.bling_enrichment_logs.count_documents({"status": "error"})
    not_found = await db.bling_enrichment_logs.count_documents({"status": "not_found"})
    return {"total": total, "success": success, "errors": errors, "not_found": not_found}
