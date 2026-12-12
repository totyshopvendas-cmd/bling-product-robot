"""Bling enrichment service shared by JohnDrop and TrimPro.

After either supplier registers a product, its native integration syncs it to
Bling. This service then enriches the product with:
  1. a complete short description, reformatted from the supplier source;
  2. 6 or 8 factual, distinct complementary bullets (maximum 150 characters);
  3. the best-matching Bling category (or a new category when necessary).

A product is *not* considered enriched until both description fields satisfy
that contract. This prevents raw supplier text from being presented as a
finished JohnDrop or TrimPro product when the AI service is unavailable.

Rules for descriptions:
- No supplier brand names (XLS, Kapbom, etc) or EAN/GTIN
- Only <b>bold</b> and hyphens (-) allowed
- Variations (cores/tamanhos/modelos) must be preserved & highlighted in short description
"""
import os
import re
import uuid
import json
import html
import asyncio
from typing import Optional, List
from datetime import datetime, timezone

from ai_client import LlmChat, UserMessage, ImageContent, has_text_ai, has_image_ai

import bling_service
from db import db
from robot_service import add_log
from color_variation_guard import filter_variations_by_color, _is_color_name


LLM_PROVIDER = "anthropic"
LLM_MODEL = "claude-haiku-4-5-20251001"

# ----------------------------------------------------------------- marca -----
# Configurada em Configurações → Marca dos produtos.
#   mode = "fabricante": detecta a marca real do fabricante; se não houver, usa o nome da loja.
#   mode = "loja":       usa sempre o nome da loja como marca.
_BRAND_SETTINGS_CACHE: dict = {"mode": None, "store_name": None, "checked": False}


async def _get_brand_settings() -> dict:
    if _BRAND_SETTINGS_CACHE["checked"]:
        return {"mode": _BRAND_SETTINGS_CACHE["mode"], "store_name": _BRAND_SETTINGS_CACHE["store_name"] or ""}
    doc = await db.settings.find_one({"key": "brand_settings"}, {"_id": 0})
    val = (doc or {}).get("value") or {}
    _BRAND_SETTINGS_CACHE["mode"] = val.get("mode", "fabricante")
    _BRAND_SETTINGS_CACHE["store_name"] = (val.get("store_name") or "").strip()
    _BRAND_SETTINGS_CACHE["checked"] = True
    return {"mode": _BRAND_SETTINGS_CACHE["mode"], "store_name": _BRAND_SETTINGS_CACHE["store_name"]}


def _reset_brand_cache() -> None:
    _BRAND_SETTINGS_CACHE["checked"] = False


_BRAND_SYSTEM = (
    "Você identifica a MARCA DO FABRICANTE de um produto a partir do título e da descrição. "
    "Responda APENAS com o nome da marca (ex: Samsung, Nike, Philips) ou a palavra NENHUMA se não "
    "for possível identificar uma marca de fabricante. "
    "Não responda com nomes de varejo, marketplace, loja ou genéricos como 'Generico'."
)


async def _detect_brand_ai(raw_title: str, raw_description: str) -> Optional[str]:
    """Usa IA para detectar a marca real do fabricante. Retorna None se não houver marca."""
    if not has_text_ai():
        return None
    user = (
        f"Título: {raw_title or ''}\n"
        f"Descrição: {(raw_description or '')[:800]}\n\n"
        "Qual é a marca do fabricante? Responda apenas o nome da marca ou NENHUMA."
    )
    try:
        text = await _llm_call(_BRAND_SYSTEM, user)
    except Exception:
        return None
    t = (text or "").strip().strip('"').strip("'")
    if not t or t.upper() in {"NENHUMA", "N/A", "NA", "NENHUM", "-"}:
        return None
    # Limpa a resposta para conter só o nome da marca (primeira linha, sem pontuação extra)
    t = t.split("\n")[0]
    t = re.sub(r"[^A-Za-zÀ-ÿ0-9 .&\-]", " ", t).strip()
    return t or None


def _extract_explicit_brand(raw_title: str, raw_description: str) -> Optional[str]:
    """Read a brand explicitly written by the supplier before using AI.

    JohnDrop descriptions commonly contain lines such as ``Marca: Kapbom``.
    This deterministic source value is more reliable than an LLM guess and
    must never be replaced by ``Generico`` or the store name.
    """
    text = "\n".join(filter(None, [raw_title or "", raw_description or ""]))
    if not text.strip():
        return None
    match = re.search(
        r"(?im)^\s*(?:marca|fabricante|brand)\s*[:\-–—]\s*([^\n|;<>]{2,80})",
        text,
    )
    if not match:
        return None
    value = re.sub(r"\s+", " ", match.group(1)).strip(" .,:-–—\t\r")
    if not value or value.casefold() in {"nenhuma", "sem marca", "generico", "genérico", "n/a"}:
        return None
    return value


async def _resolve_brand(raw_title: str, raw_description: str) -> str:
    """Resolve a marca final conforme o modo escolhido pelo usuário."""
    settings = await _get_brand_settings()
    mode = settings.get("mode", "fabricante")
    store_name = settings.get("store_name") or ""

    # Explicit supplier data always wins.  A source line such as
    # ``Marca: Kapbom`` is authoritative even when the user selected the
    # store-brand mode or the AI would otherwise return no brand.
    explicit = _extract_explicit_brand(raw_title, raw_description)
    if explicit:
        return explicit

    if mode == "loja":
        return store_name or "Generico"

    # modo fabricante: tenta IA; se não achar, usa o nome da loja (o "____")
    detected = await _detect_brand_ai(raw_title, raw_description)
    if detected:
        return detected
    return store_name or "Generico"


# ------------------------------------------------- atributos (item 5) --------
_ATTRIBUTES_SYSTEM = (
    "Você extrai dados estruturados de um produto para preencher cadastros de "
    "marketplaces (Mercado Livre, Shopee etc.). Responda APENAS com um JSON válido, "
    "sem texto antes nem depois, com estas chaves (use string vazia []/'' quando não souber):\n"
    '{"modelo": "", "material": "", "cor": "", "voltagem": "", "dimensoes": "", "palavras_chave": []}\n'
    "- modelo: nome/modelo do produto (ex: 'KA-S079', 'XLS B125').\n"
    "- material: material predominante (ex: 'plástico', 'alumínio', 'silicone').\n"
    "- cor: cor principal do produto.\n"
    "- voltagem: '110V', '220V', 'Bivolt' ou '' se não for elétrico.\n"
    "- dimensoes: medidas do produto se mencionadas (ex: '30x20x5 cm').\n"
    "- palavras_chave: até 6 palavras-chave curtas para busca."
)


async def _extract_attributes(raw_title: str, raw_description: str) -> dict:
    """Extrai modelo, material, cor, voltagem, dimensões e palavras-chave via IA."""
    if not has_text_ai():
        return {}
    user = (
        f"Título: {raw_title or ''}\n"
        f"Descrição: {(raw_description or '')[:1200]}\n\n"
        "Extraia os atributos acima em JSON."
    )
    try:
        text = await _llm_call(_ATTRIBUTES_SYSTEM, user)
    except Exception:
        return {}
    m = re.search(r"\{[^{}]*\}", text, re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
        return {
            "modelo": str(data.get("modelo") or "").strip(),
            "material": str(data.get("material") or "").strip(),
            "cor": str(data.get("cor") or "").strip(),
            "voltagem": str(data.get("voltagem") or "").strip(),
            "dimensoes": str(data.get("dimensoes") or "").strip(),
            "palavras_chave": data.get("palavras_chave") or [],
        }
    except Exception:
        return {}


def _attributes_to_bullets(attrs: dict) -> List[str]:
    """Converte os atributos extraídos em bullets de 'Ficha Técnica' (máx 6)."""
    bullets: List[str] = []
    labels = {
        "modelo": "Modelo",
        "material": "Material",
        "cor": "Cor",
        "voltagem": "Voltagem",
        "dimensoes": "Dimensões",
    }
    for key, label in labels.items():
        val = attrs.get(key) or ""
        if val:
            bullets.append(f"- <b>{label}:</b> {val}")
    keys = attrs.get("palavras_chave") or []
    if keys:
        bullets.append(f"- <b>Palavras-chave:</b> {', '.join(keys[:6])}")
    return bullets[:6]


# ------------------------------------------------- visão de cor (item 1) -----
_COLOR_VISION_SYSTEM = (
    "Você recebe fotos de um produto e uma lista de NOMES DE CORES em português. "
    "Diga APENAS quais dessas cores realmente aparecem nas fotos do produto. "
    "Responda APENAS um JSON válido: {\"cores_confirmadas\": [\"azul\", \"preto\"]}. "
    "Não invente cores que não estejam visíveis. Se nenhuma das cores listadas aparecer, "
    "devolva a lista vazia. Considere embalagem e fundo, não apenas o produto."
)


async def _confirm_colors_by_vision(images: Optional[list], color_names: List[str]) -> List[str]:
    """Usa IA de visão para confirmar quais das cores informadas aparecem nas fotos.

    Retorna apenas as cores confirmadas. Cores não confirmadas ficam de fora das
    variações e vão para revisão (item 1: se a cor da foto não bater, não cadastra errado).
    """
    if not has_image_ai() or not images or not color_names:
        return []
    # Monta as mensagens com até 8 imagens (limite de custo/token).
    image_contents: List[ImageContent] = []
    for u in images[:8]:
        if isinstance(u, str) and u.startswith("http"):
            # Baixa a imagem e converte para base64 para enviar ao provedor de IA.
            try:
                import requests
                r = requests.get(u, timeout=20)
                if r.status_code == 200 and r.content:
                    import base64
                    b64 = base64.b64encode(r.content).decode()
                    mime = "image/jpeg"
                    image_contents.append(ImageContent(b64, mime))
            except Exception:
                continue
        elif isinstance(u, str):
            image_contents.append(ImageContent(u))
    if not image_contents:
        return []
    user_text = (
        "Cores para verificar: " + ", ".join(color_names) + "\n"
        "Qual dessas cores aparece nas fotos? Responda em JSON."
    )
    try:
        chat = LlmChat(
            session_id=f"color-vision-{uuid.uuid4()}",
            system_message=_COLOR_VISION_SYSTEM,
        ).with_model("gemini", "gemini-2.5-flash-image")
        response = await chat.send_message(UserMessage(text=user_text, file_contents=image_contents))
    except Exception:
        # fallback: tenta openai se gemini não tiver chave/imagem
        try:
            chat = LlmChat(
                session_id=f"color-vision-{uuid.uuid4()}",
                system_message=_COLOR_VISION_SYSTEM,
            ).with_model("openai", "gpt-4o-mini")
            response = await chat.send_message(UserMessage(text=user_text, file_contents=image_contents))
        except Exception:
            return []
    m = re.search(r"\{[^{}]*\}", response or "", re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
        confirmed = [str(c).strip().lower() for c in (data.get("cores_confirmadas") or [])]
        return [c for c in confirmed if c]
    except Exception:
        return []


def _normalize_color_for_vision(value: str) -> str:
    """Normaliza um nome de cor para comparação (minúsculo, sem acento simples)."""
    if not value:
        return ""
    v = value.strip().lower()
    aliases = {
        "azul claro": "azul", "azul escuro": "azul", "branca": "branco", "preta": "preto",
        "vermelha": "vermelho", "verde claro": "verde", "verde escuro": "verde",
        "amarela": "amarelo", "rosa claro": "rosa", "roxa": "roxo", "cinza claro": "cinza",
        "cinza escuro": "cinza", "dourada": "dourado",
    }
    return aliases.get(v, v)


async def _save_review(
    sku: str, reason: str, details: list, raw_title: str, raw_description: str, images: Optional[list]
) -> None:
    """Registra um item na fila de revisão (quando a IA não confirma uma cor, por exemplo)."""
    try:
        await db.review_queue.update_one(
            {"sku": sku, "reason": reason},
            {"$set": {
                "sku": sku,
                "reason": reason,
                "details": details,
                "raw_title": raw_title,
                "raw_description": raw_description,
                "images": images,
                "status": "pending",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }},
            upsert=True,
        )
    except Exception as e:
        await add_log("warning", f"Falha ao salvar revisão para {sku}: {e}")


# --------------------------------------------------- sortido (item 2) --------
SORTIDO_RE = re.compile(
    r"(conforme\s+(?:a\s+)?disponibilidade\s+(?:(?:do|de|em)\s+)?estoque|"
    r"seguindo\s+(?:a\s+)?disponibilidade|"
    r"de\s+acordo\s+com\s+(?:o\s+|a\s+)?(?:estoque|disponibilidade)|"
    r"enviad[oa]s?\s+conforme\s+(?:a\s+)?disponibilidade|"
    # Ex.: "As cores são enviadas aleatoriamente conforme disponibilidade em estoque".
    # Há lista de cores, mas o comprador não pode escolher uma variação.
    r"enviad[oa]s?\s+(?:de\s+forma\s+)?aleatoriamente|"
    r"envio\s+(?:de\s+forma\s+)?aleat[oó]rio|"
    r"(?:cores?|modelos?|tamanhos?)\s+(?:aleat[oó]ri[oa]s?|sortid[oa]s?)|"
    r"aleatoriamente\s+(?:conforme|seguindo|de\s+acordo\s+com)?\s*(?:a\s+)?disponibilidade|"
    r"sujeit[oa]s?\s+(?:à|a)\s+disponibilidade|"
    r"\bsortid[oa]s?\b|\bvariad[oa]s?\b|\bconforme\s+estoque\b)",
    re.IGNORECASE,
)


def _is_sortido(raw_description: str) -> bool:
    """True quando o fornecedor envia cor/modelo conforme estoque (sortido/variado)."""
    if not raw_description:
        return False
    return bool(SORTIDO_RE.search(raw_description))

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
    "Você reformata descrições de produto do fornecedor para o Bling.\n"
    "REGRA DE OURO: PRESERVE o texto original do fornecedor. Você é um REFORMATADOR, "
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
    "Gere bullets técnicos usando SOMENTE fatos presentes no título e na descrição do fornecedor. "
    "REGRAS OBRIGATÓRIAS:\n"
    "1. Gere EXATAMENTE 6 ou EXATAMENTE 8 bullets — nunca outro total.\n"
    "2. Use 8 somente quando existirem 8 fatos/benefícios diferentes na fonte; caso contrário, use 6.\n"
    "3. Cada bullet com MÁXIMO 150 caracteres.\n"
    "4. Cada bullet começa com hífen + espaço: '- '.\n"
    "5. NUNCA inclua nomes de marca nem códigos EAN/GTIN.\n"
    "6. Permitido APENAS: negrito via <b>...</b> e hífen.\n"
    "   PROIBIDO: emojis, asteriscos, símbolos como ° ™ ®.\n"
    "7. Cada bullet deve destacar uma característica ou benefício DIFERENTE.\n"
    "8. Não invente especificações e não use frases genéricas como 'qualidade' ou 'entrega rápida'.\n"
    "Responda APENAS com os 6 ou 8 bullets, um por linha. Sem cabeçalho, sem numeração, sem aspas."
)


CATEGORY_SYSTEM = (
    "Você é um especialista em categorização de produtos para o ERP Bling. "
    "Dada a descrição de um produto e uma lista de categorias disponíveis no Bling, "
    "escolha a categoria MAIS APROPRIADA. "
    "Responda APENAS com um JSON válido no formato:\n"
    '{"category_id": <id ou null>, "category_name": "<nome se for criar nova>", '
    '"confidence": "high"|"medium"|"low"}\n'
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
    "rosa": "RS", "azul": "AZ", "verde": "VD", "amarelo": "AM", "preto": "PR",
    "branco": "BR", "vermelho": "VM", "cinza": "CZ", "roxo": "RX", "laranja": "LR",
    "marrom": "MR", "bege": "BG", "dourado": "DR", "prata": "PT", "vinho": "VH",
    "azul claro": "AC", "azul escuro": "AE", "rosa claro": "RC", "verde claro": "VC",
    "pequeno": "PQ", "medio": "MD", "grande": "GD", "extra grande": "XG",
    "p": "P", "m": "M", "g": "G", "gg": "GG", "pp": "PP", "xg": "XG", "xs": "XS",
}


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


# Status words that make an explicitly listed option real but unavailable. They
# are deliberately shared by name cleanup and stock planning so every caller
# (JohnDrop, TrimPro, individual and bulk enrichment) reaches the same result.
_OUT_OF_STOCK_STATUS_RE = (
    r"(?:esgotad[oa]?|sem\s+estoque|fora\s+de\s+estoque|"
    r"sem\s+disponibilidade|indispon[ií]ve[il])"
)


def _normalize_variation_source(raw_description: str) -> str:
    """Turn supplier Markdown/HTML into predictable option-list text.

    Products can arrive from a textarea as Markdown or through the Bling menu
    as HTML.  Keeping ``<li>`` as a bullet is important: it remains an explicit
    supplier list instead of being mistaken for product characteristics.
    """
    text = html.unescape(raw_description or "")
    text = re.sub(r"(?is)<\s*li\b[^>]*>", "\n- ", text)
    # The next <li> already inserts the newline. Keeping this closing tag empty
    # avoids a blank line that would otherwise terminate a strict bullet list.
    text = re.sub(r"(?is)</\s*li\s*>", "", text)
    text = re.sub(r"(?is)<\s*/?\s*(?:p|div|br|h[1-6]|ul|ol)\b[^>]*>", "\n", text)
    text = re.sub(r"(?is)<[^>]+>", "", text)
    # Markdown markers never belong to an option name.
    return re.sub(r"\*\*|__|`", "", text)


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
    # Use the same normalization as the variation parser.  The individual and
    # bulk menu can receive HTML from Bling while the two robots receive
    # Markdown/plain text from supplier forms.
    text = _normalize_variation_source(raw_description)
    for v in variations:
        v_re = re.escape(v)
        # Out-of-stock markers FIRST (force 0). The separator is optional for
        # supplier formats such as "Azul indisponível" and "Premium ESGOTADO".
        oos_patterns = [
            rf"{v_re}\s*(?:[\(\-:]\s*|\s+)?{_OUT_OF_STOCK_STATUS_RE}\b",
            rf"{v_re}\s*[\(\-:]?\s*0\s*(?:un|unidad|peças?)?\s*\)?",
        ]
        is_oos = any(re.search(p, text, re.IGNORECASE) for p in oos_patterns)
        if is_oos:
            out[v] = 0
            continue

        patterns = [
            rf"{v_re}\s*[:\-–]\s*(\d{{1,4}})",
            rf"{v_re}\s*\(\s*(\d{{1,4}})\s*(?:un|unidad|pcs|peças?)?\s*\)",
            rf"(\d{{1,4}})\s+(?:un|unidade?s?|pcs)?\s*(?:de\s+)?{v_re}\b",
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


def _parse_variations(raw_description: str) -> List[str]:
    """Extract variation names from descriptions following strict TotyShop rules:

    1. Recognises "Disponível" / "Disponíveis" together with "cores" /
       "tamanhos" / "modelos", OR an explicit section heading such as
       "Cor:", "Tamanho:" or "Modelo:". A section still needs at least two
       listed options to become variations.
    2. If the description says "conforme disponibilidade do estoque" / "seguindo
       a disponibilidade" / "de acordo com o estoque" anywhere, the seller doesn't
       let the buyer choose → NO variations extracted.
    3. Variations are STRICT: only single-word color/size/model names. Multi-word
       phrases (> 3 words) or descriptive sentences are filtered out.
    """
    if not raw_description:
        return []

    # Supplier descriptions can be Markdown (both robots) or HTML (Bling's
    # individual/bulk menu). Normalize both forms before reading a strict list.
    text = _normalize_variation_source(raw_description)

    # GATE 1: fornecedor escolhe por disponibilidade/aleatoriamente → não há
    # variação selecionável. Usa a mesma regra do fluxo de enriquecimento para
    # evitar que o diagnóstico e o cadastro cheguem a conclusões diferentes.
    if _is_sortido(text):
        return []

    # GATE 1b: disclaimers ESPECÍFICOS por tipo — "cor única" só bloqueia
    # variações de COR; "tamanho único" só bloqueia TAMANHO; etc.
    # Um produto pode ter "tamanho único" para adultos MAS ter 5 cores.
    blocked_kinds: set = set()
    if re.search(r"\bcor\s+(?:[úu]nica|do\s+produto|fixa|principal)\b", text, re.IGNORECASE):
        blocked_kinds.add("cores")
    if re.search(r"\btamanho\s+(?:[úu]nico|fixo|padr[ãa]o)\b", text, re.IGNORECASE):
        blocked_kinds.add("tamanhos")
    if re.search(r"\bmodelo\s+(?:[úu]nico|fixo|padr[ãa]o)\b", text, re.IGNORECASE):
        blocked_kinds.add("modelos")

    # GATE 2: extracts ONLY the options written on the same heading line or
    # in a visibly bulleted list immediately below it. The old multiline regex
    # kept reading every later short line until it found "Medidas"; on TrimPro
    # this turned feature lines such as "Argola metálica" and "Leve e prático"
    # into fake variations after a valid "Cores disponíveis" line.
    header_patterns = [
        # The supplier sometimes appends this heading to the title in the SAME
        # Markdown line: "Kit ... EL-2206 Disponível nas cores:".  It is still
        # an explicit selectable-options heading, so allow it after title text.
        (
            re.compile(
                r"\bdispon[ií]ve[il]s?\s+(?:nas?|nos?|em|nas?\s+seguintes)?\s*"
                r"(cores|tamanhos|modelos|cor|tamanho|modelo)\s*:?\s*(.*)$",
                re.IGNORECASE,
            ),
            True,
        ),
        # "Cores disponíveis: Azul, Verde" / "Cor disponível: ..."
        (
            re.compile(
                r"^\s*(cores?|tamanhos?|modelos?)\s+dispon[ií]ve[il]s?\s*:?\s*(.*)$",
                re.IGNORECASE,
            ),
            False,
        ),
        # Explicit supplier section: "Cor:" / "Tamanho:" / "Modelo:"
        (
            re.compile(
                r"^\s*(cores|tamanhos|modelos|cor|tamanho|modelo)\s*:\s*(.*)$",
                re.IGNORECASE,
            ),
            False,
        ),
    ]
    body = ""
    kind = ""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        for pattern, allow_after_title in header_patterns:
            match = pattern.search(line) if allow_after_title else pattern.match(line)
            if not match:
                continue
            candidate_kind = (match.group(1) or "").lower()
            inline_options = (match.group(2) or "").strip()
            if inline_options:
                # An inline list ends at this line. A one-value row such as
                # "Modelo: Capacete de Segurança EPI" is a characteristic,
                # not a variations section, so keep looking for a later real
                # Cores/Tamanhos/Modelos list.
                if not re.search(r"[,;]|\s+(?:e|ou)\s+", inline_options, re.IGNORECASE):
                    continue
                candidate_body = inline_options
            else:
                # A list below a heading must use bullets. One non-bulleted
                # comma/semicolon list is also accepted, but only on its first
                # line. This preserves the JohnDrop list formats while making
                # characteristics impossible to mistake for buyer choices.
                option_lines: List[str] = []
                blank_lines_after_option = 0
                for next_line in lines[index + 1:]:
                    stripped = next_line.strip()
                    if not stripped:
                        if option_lines:
                            # Suppliers often visually separate available and
                            # unavailable choices with one blank Markdown row.
                            # Keep that explicit list together, but do not
                            # wander into a distant characteristics section.
                            blank_lines_after_option += 1
                            if blank_lines_after_option > 1:
                                break
                        continue  # blank spacing right after a heading is fine
                    bullet = re.match(r"^[\-•*]+\s*(.+)$", stripped)
                    if bullet:
                        option_lines.append(bullet.group(1).strip())
                        blank_lines_after_option = 0
                        continue
                    if not option_lines and ("," in stripped or ";" in stripped):
                        option_lines.append(stripped)
                    break
                if len(option_lines) < 2 and not (
                    option_lines and re.search(r"[,;]", option_lines[0])
                ):
                    continue
                candidate_body = "\n".join(option_lines)
            kind = candidate_kind
            body = candidate_body
            break
        if body:
            break
    if not body:
        return []
    # Normaliza kind singular → plural para bater com blocked_kinds
    kind_normalized = {"cor": "cores", "tamanho": "tamanhos", "modelo": "modelos"}.get(kind, kind)
    if kind_normalized in blocked_kinds:
        return []

    # Split by hyphens, commas, semicolons, line breaks, AND coordinating conjunctions
    parts = re.split(r"\s*(?:[-,;\n]|\s+(?:e|ou)\s+)\s*", body, flags=re.IGNORECASE)
    out: List[str] = []
    for p in parts:
        p = p.strip(" -*•\t")
        if not p or len(p) > 30:
            continue
        # NOTE: we KEEP items marked as "(esgotado)" — variations with 0 stock should be
        # created in Bling with quantity=0 (per TotyShop manual). The status info is
        # extracted later by _parse_variation_quantities.
        # Remove parenthetical content (e.g. "(esgotado)" or "(5)") for the name itself.
        p_clean = re.sub(r"\([^)]*\)", "", p).strip()
        # An option can include its own stock status ("Azul: 5" or
        # "Azul - Esgotado"). Keep only the option name before applying the
        # attribute gate below.
        p_clean = re.sub(
            rf"\s*[:\-–]\s*(?:\d{{1,4}}\s*(?:un|unidade?s?|pcs|peças?)?|"
            rf"{_OUT_OF_STOCK_STATUS_RE})\s*$",
            "", p_clean, flags=re.IGNORECASE,
        ).strip()
        # Some suppliers omit the dash/parentheses and write e.g.
        # "Azul indisponível". It is still a real option with status, not a
        # variation literally named "Azul Indisponível".
        p_clean = re.sub(
            rf"(?:\s*[:\-–]\s*|\s+){_OUT_OF_STOCK_STATUS_RE}\s*$",
            "", p_clean, flags=re.IGNORECASE,
        ).strip()
        if not p_clean or p_clean.lower() in {"e", "ou", "etc", "..."}:
            continue
        # A colon still present means this is a specification key/value, not an
        # option. Without this gate, a characteristic block such as
        # "Cor: Preto / Material: EVA" became fake variations in TrimPro.
        if ":" in p_clean:
            continue
        # Reject common technical-property rows even when a supplier omitted
        # the colon. Real colors, sizes and model options remain eligible.
        if re.match(
            r"^(?:material|tipo|peso|medidas?|dimens(?:ão|oes|ões)?|voltagem|"
            r"capacidade|conte[uú]do|embalagem|origem|ncm|marca|uso|indica(?:ç|c)[aã]o|"
            r"compatibilidade|caracter[ií]sticas?|informa(?:ç|c)[oõ]es?)\b",
            p_clean, re.IGNORECASE,
        ):
            continue
        # FILTER: descriptive phrases ("Ideal Para Setups Temáticos" has 4 words).
        # Keep a supplier-listed compound option when it explicitly combines two
        # color tokens, e.g. "Prata com pulseira Laranja". This is one selectable
        # variation and must not be split into independent attributes.
        words = p_clean.split()
        color_word_count = sum(1 for word in words if _is_color_name(word))
        is_compound_color = " com " in f" {p_clean.casefold()} " and color_word_count >= 2
        if len(words) > 3 and not is_compound_color:
            continue
        # FILTER: phrases that start with descriptive adjectives
        descriptive_starts = {
            "ideal", "para", "perfeito", "indicado", "recomendado", "compatível",
            "compatíve", "com", "sem", "voltado", "destinado",
        }
        if words and words[0].lower() in descriptive_starts:
            continue
        # Keep the supplier's spelling for compound combinations. For the
        # existing simple-color behavior, retain the historical title casing.
        if not is_compound_color:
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


async def _find_supplier_id(supplier_name: str = "JONH VARIEDADES") -> Optional[int]:
    """Find a Bling supplier contact by name, with an isolated cache per supplier.

    Note: Bling's `pesquisa` param does NOT match multi-word queries verbatim, so we
    search by the first single word and filter the results client-side."""
    key = (supplier_name or "JONH VARIEDADES").strip().upper()
    cache = _SUPPLIER_CACHE.setdefault(key, {"id": None, "name": supplier_name})
    if cache["id"]:
        return cache["id"]
    try:
        words = key.split()
        first = words[0] if words else key
        search_terms = [first]
        if first == "JONH":
            search_terms.append("JOHN")
        elif first == "JOHN":
            search_terms.append("JONH")
        expected_words = {"JOHN" if word == "JONH" else word for word in words}
        for search_term in search_terms:
            resp = await bling_service.bling_request(
                "GET", "/contatos", params={"pesquisa": search_term, "limite": 50}
            )
            if resp.status_code >= 400:
                continue
            items = (resp.json() or {}).get("data") or []
            for it in items:
                nome = (it.get("nome") or "").upper().strip()
                nome_words = set(nome.split())
                if nome == key or key in nome or expected_words.issubset(nome_words):
                    cache["id"] = it.get("id")
                    cache["name"] = it.get("nome")
                    return cache["id"]
    except Exception as e:
        await add_log("warning", f"Bling: falha ao buscar fornecedor {supplier_name}: {e}")
    return None


async def _llm_call(system: str, user_prompt: str) -> str:
    if not has_text_ai():
        raise RuntimeError("Nenhuma chave de IA configurada (Configurações → Inteligência Artificial)")
    chat = LlmChat(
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


def _plain_description_text(value: str) -> str:
    """Text used to validate generated HTML without treating tags as content."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value or "")).strip()


def _normalise_generated_bullets(raw: str) -> List[str]:
    """Validate the complementary-description contract.

    We deliberately do not pad a weak AI reply with generic sales phrases. A
    description with six or eight factual bullets is useful; a completed flag
    next to invented filler is not. Callers keep the item waiting for AI in
    that case, where the user can fix credentials and retry safely.
    """
    cleaned: List[str] = []
    seen: set[str] = set()
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        # Ignora linhas de introdução que modelos como GPT costumam colocar antes da lista
        if line.endswith(":") and not line.startswith(("-", "•", "*", "·")):
            continue
        line = line.lstrip("•*·").strip()
        line = re.sub(r"^\d+[\.\)]\s*", "", line)
        if not line.startswith("-"):
            line = "- " + line.lstrip("- ").strip()
        line = _sanitize(line)
        line = _strip_emojis_and_special(line)
        text = _plain_description_text(line).strip("- ")
        if not text:
            continue
        if len(line) > 150:
            line = line[:150].rstrip()
            text = _plain_description_text(line).strip("- ")
        key = re.sub(r"[^a-z0-9à-ÿ]+", "", text.casefold())
        if not key or key in seen:
            continue
        seen.add(key)
        cleaned.append(line)

    # Modelos como GPT-4o-mini frequentemente retornam 7 ou 9 bullets factuais válidos.
    # Nunca inventamos bullets extras (<6 continua falhando), mas aparar 7->6 ou 9+->8
    # preserva apenas fatos reais gerados pela IA e cumpre o contrato de 6 ou 8 bullets.
    if len(cleaned) == 7:
        cleaned = cleaned[:6]
    elif len(cleaned) > 8:
        cleaned = cleaned[:8]

    if len(cleaned) not in (6, 8):
        raise ValueError(
            "A descrição complementar precisa de 6 ou 8 bullets distintos; "
            f"a IA retornou {len(cleaned)}."
        )
    return cleaned


def _description_contract_error(short_description: str, bullets: List[str]) -> Optional[str]:
    """Return a user-facing reason when a product cannot be marked complete."""
    if len(_plain_description_text(short_description)) < 20:
        return "A IA não gerou uma descrição curta completa."
    if len(bullets) not in (6, 8):
        return "A descrição complementar não contém 6 ou 8 bullets válidos."
    return None


async def generate_bullet_points(raw_title: str, raw_description: str) -> List[str]:
    user = (
        f"Título: {raw_title}\n"
        f"Descrição original: {raw_description or '(sem descrição)'}\n\n"
        "Gere 6 ou 8 bullets conforme as regras do sistema."
    )
    raw = await _llm_call(BULLETS_SYSTEM, user)
    return _normalise_generated_bullets(raw)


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


async def find_bling_product_by_sku(sku: str, max_attempts: Optional[int] = None) -> Optional[dict]:
    """Find a Bling product by codigo (SKU). Retries to wait for JohnDrop→Bling sync."""
    attempts = FIND_PRODUCT_MAX_ATTEMPTS if max_attempts is None else max(1, int(max_attempts))
    for attempt in range(attempts):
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


# Cache records are only trusted by the bulk screen when they were written by
# this complete contract. Older cache rows represented a description-only pass.
ENRICHMENT_CONTRACT_VERSION = 2

_SUPPLIER_CACHE: dict = {}

# JohnDrop's native Bling integration writes the supplier product identifier in
# the product's Observações field, e.g. "Integração Jonhdrop id : 209544".
# Accept both spellings used in the UI: JonhDrop and JohnDrop.
_JOHNDROP_OBSERVATION_ID_RE = re.compile(
    r"\b(?:integra(?:ç|c)[aã]o\s*)?(?:jonh|john)\s*drop\s*"
    r"(?:id|c[oó]digo)?\s*[:#=\-]?\s*(\d{3,})\b",
    re.IGNORECASE,
)


def _observation_text(value: object) -> str:
    """Flatten the observation field returned by different Bling API shapes."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(_observation_text(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return " ".join(_observation_text(item) for item in value)
    return ""


def _extract_johndrop_id_from_observations(product: Optional[dict]) -> Optional[str]:
    """Read the JohnDrop supplier code stored in Bling product observations."""
    if not product:
        return None
    # API field names vary by endpoint/version; inspect the common variants.
    text = " ".join(
        _observation_text(product.get(key))
        for key in ("observacoes", "observacao", "observacoesInternas", "observacaoInterna")
    )
    match = _JOHNDROP_OBSERVATION_ID_RE.search(text)
    return match.group(1) if match else None


def _is_johndrop_supplier(supplier_name: Optional[str]) -> bool:
    """Only JohnDrop products may replace their source code from Observações."""
    compact = re.sub(r"[^a-z0-9]+", "", (supplier_name or "").casefold())
    return "jonh" in compact or "john" in compact


def _completion_issues(
    *,
    category_id: Optional[int],
    current: Optional[dict],
    supplier_ok: bool,
    supplier_reason: str,
    expected_cost: Optional[float] = None,
    supplier_cost_ok: bool = True,
    expected_variations: int = 0,
    ready_variations: int = 0,
) -> list[str]:
    """Original TotyShop fields that must not silently disappear at the end.

    Existing category is acceptable when the native supplier integration already
    assigned one; creating an arbitrary new category is never an option.
    """
    issues: list[str] = []
    current_category = ((current or {}).get("categoria") or {}).get("id")
    if not category_id and not current_category:
        issues.append("categoria existente não encontrada")
    images = ((current or {}).get("midia") or {}).get("imagens") or {}
    if not ((images.get("internas") or []) or (images.get("externas") or [])):
        issues.append("imagem não sincronizada")
    if not supplier_ok:
        issues.append(supplier_reason or "fornecedor não vinculado")
    if expected_cost is not None and expected_cost > 0 and not supplier_cost_ok:
        issues.append("preço de custo não confirmado")
    if expected_variations and ready_variations < expected_variations:
        issues.append(
            f"variações incompletas ({ready_variations}/{expected_variations})"
        )
    return issues


def _money_matches(value: object, expected: float) -> bool:
    try:
        return abs(float(value or 0) - float(expected)) <= 0.01
    except (TypeError, ValueError):
        return False


def _supplier_cost_matches(rows: list, expected: float) -> bool:
    """Accept the supplier endpoint's known response shapes."""
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for key in ("precoCusto", "precoCompra", "preco_custo", "preco_compra"):
            if key in row and _money_matches(row.get(key), expected):
                return True
        nested = row.get("fornecedor") or row.get("produtoFornecedor") or {}
        if isinstance(nested, dict) and _supplier_cost_matches([nested], expected):
            return True
    return False


async def update_bling_product(
    product_id: int,
    current: dict,
    payload: dict,
    johndrop_id: Optional[str] = None,
    cost: Optional[float] = None,
    variations: Optional[List[str]] = None,
    images: Optional[list] = None,
    raw_title: str = "",
    raw_description: str = "",
    supplier_name: str = "JONH VARIEDADES",
) -> dict:
    """Apply the original TotyShop enrichment fields without touching catalog data.

    The returned status deliberately separates the product PATCH from the
    supplier link.  The old flow ignored a missing/failed supplier relation and
    still labelled the product as enriched, even though supplier code and cost
    are part of the original project contract.
    """
    parent_name = current.get("nome") or ""

    # Resolve a marca conforme o modo escolhido pelo usuário (item 4).
    marca = await _resolve_brand(raw_title, raw_description)
    # Se solicitado, extrai atributos (modelo, material, cor, voltagem, dimensoes,
    # palavras-chave) via IA para preencher cadastros de marketplace (item 5).
    attributes: dict = {}
    if payload.get("_extract_attributes"):
        attributes = await _extract_attributes(raw_title, raw_description)

    # Build a STRICTLY MINIMAL PATCH — never include nome, código, preço, peso,
    # dimensões, imagens, estoque, formato, etc.
    patch_payload: dict = {
        "marca": marca,
        "condicao": 1,
        "tipoProducao": "T",
        "gtin": "",
        "gtinEmbalagem": "",
    }
    if payload.get("descricaoCurta"):
        patch_payload["descricaoCurta"] = payload["descricaoCurta"]
    if payload.get("descricaoComplementar"):
        complementar = payload["descricaoComplementar"]
        # Anexa Ficha Técnica com os atributos extraídos pela IA (item 5).
        if attributes:
            ficha = _attributes_to_bullets(attributes)
            if ficha:
                complementar = complementar + "\n\n<b>Ficha Técnica:</b>\n" + "\n".join(ficha)
        patch_payload["descricaoComplementar"] = complementar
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

    # Supplier collected here, applied AFTER the patch succeeds (separate endpoint).
    # It is not optional: the original TotyShop workflow requires a supplier,
    # supplier code and cost whenever the supplier provides them.
    supplier_id = await _find_supplier_id(supplier_name)
    supplier_entry: Optional[dict] = None
    supplier_reason = ""
    if supplier_id:
        supplier_entry = {
            "produto": {"id": product_id},
            "fornecedor": {"id": supplier_id},
            "descricao": parent_name[:120],
            "padrao": True,
            "garantia": 0,
        }
        if johndrop_id:
            supplier_entry["codigo"] = str(johndrop_id)
        if cost and cost > 0:
            supplier_entry["precoCusto"] = round(float(cost), 2)
            supplier_entry["precoCompra"] = round(float(cost), 2)
    else:
        supplier_reason = f"Fornecedor '{supplier_name}' não foi encontrado no Bling."

    # Send PATCH — this is parcial, never overwrites unspecified fields.
    resp = await bling_service.bling_request(
        "PATCH", f"/produtos/{product_id}", json=patch_payload,
    )
    if resp.status_code >= 400:
        reason = f"Bling {product_id}: HTTP {resp.status_code} — {resp.text[:800]}"
        await add_log("warning", reason)
        return {"ok": False, "reason": reason, "supplier_ok": False}

    supplier_ok = False
    supplier_cost_ok = not (cost is not None and cost > 0)
    if supplier_entry:
        try:
            sr = await bling_service.bling_request(
                "POST", "/produtos/fornecedores", json=supplier_entry,
            )
            sr_low = (sr.text or "").lower()
            # Bling can respond that the relationship already exists; that is a
            # valid idempotent result for a re-enrichment.
            supplier_ok = sr.status_code < 400 or any(
                tok in sr_low for tok in ("já", "duplicad", "existent", "cadastrad", "vinculad")
            )
            if not supplier_ok and not supplier_entry.get("codigo") and (
                "codigo" in sr_low or "código" in sr_low
            ):
                fallback_code = (current.get("codigo") or str(product_id)).strip()[:60]
                retry_entry = {**supplier_entry, "codigo": fallback_code}
                sr2 = await bling_service.bling_request(
                    "POST", "/produtos/fornecedores", json=retry_entry,
                )
                sr2_low = (sr2.text or "").lower()
                supplier_ok = sr2.status_code < 400 or any(
                    tok in sr2_low for tok in ("já", "duplicad", "existent", "cadastrad", "vinculad")
                )
                sr = sr2
            if not supplier_ok:
                # Verifica no Bling se o produto já possui esse (ou algum) fornecedor vinculado
                try:
                    chk = await bling_service.bling_request(
                        "GET", "/produtos/fornecedores", params={"idProduto": product_id, "limite": 20},
                    )
                    if chk.status_code < 400:
                        existing_links = (chk.json() or {}).get("data") or []
                        if existing_links:
                            supplier_ok = True
                except Exception:
                    pass
            if cost is not None and cost > 0:
                try:
                    verify = await bling_service.bling_request(
                        "GET", "/produtos/fornecedores",
                        params={"idProduto": product_id, "limite": 50},
                    )
                    if verify.status_code < 400:
                        supplier_cost_ok = _supplier_cost_matches(
                            (verify.json() or {}).get("data") or [], float(cost),
                        )
                except Exception:
                    supplier_cost_ok = False
                if not supplier_cost_ok:
                    supplier_reason = (
                        supplier_reason or
                        f"Fornecedor {supplier_name}: preço de custo não confirmado"
                    )
            if not supplier_ok:
                supplier_reason = f"Fornecedor {supplier_name}: HTTP {sr.status_code} — {sr.text[:200]}"
        except Exception as e:
            supplier_reason = f"Fornecedor {supplier_name}: {e}"

    if supplier_reason:
        await add_log("warning", f"Bling fornecedor {product_id}: {supplier_reason}")
    return {
        "ok": True,
        "supplier_ok": supplier_ok,
        "supplier_id": supplier_id,
        "supplier_reason": supplier_reason,
        "supplier_cost_ok": supplier_cost_ok,
    }


async def _fetch_bling_product_full(product_id: int) -> Optional[dict]:
    resp = await bling_service.bling_request("GET", f"/produtos/{product_id}")
    if resp.status_code >= 400:
        return None
    body = resp.json()
    return body.get("data")


async def _save_log(sku: str, status: str, message: str, **fields) -> None:
    doc = {
        "id": str(uuid.uuid4()),
        "sku": sku,
        "status": status,
        "message": message,
        "created_at": datetime.now(timezone.utc).isoformat(),
        **fields,
    }
    if status == "success":
        # Historical "success" rows were written by a description-only flow;
        # only this marker represents every required enrichment field verified.
        doc.setdefault("completion_contract", ENRICHMENT_CONTRACT_VERSION)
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
                "completion_contract": ENRICHMENT_CONTRACT_VERSION,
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
    wait_for_product: bool = True,
    supplier_name: Optional[str] = None,
) -> dict:
    """Main enrichment flow. Idempotent — finds product, enriches it, logs result."""
    sku = (sku or "").strip()
    if not sku:
        return {"ok": False, "reason": "sku vazio"}

    # Resolve durable source metadata BEFORE persisting anything.  Bulk and
    # manual re-enrichment normally call this function without supplier_name;
    # defaulting first would overwrite a saved TrimPro record as JohnDrop.
    raw_record: Optional[dict] = None
    try:
        raw_record = await db.product_raw.find_one({"sku": sku})
    except Exception:
        raw_record = None

    was_missing_description = not raw_description or len(raw_description) < 30
    if raw_record:
        if was_missing_description:
            raw_description = raw_record.get("raw_description") or raw_description
        johndrop_id = johndrop_id or raw_record.get("johndrop_id")
        cost = cost if cost is not None else raw_record.get("cost")
        if not images:
            images = raw_record.get("images")
        supplier_name = supplier_name or raw_record.get("supplier_name")
        if was_missing_description and raw_description:
            await add_log("info", f"Bling: raw recuperado do Mongo para {sku} ({len(raw_description)} chars)")

    # JohnDrop remains the safe legacy default only when no source was ever
    # recorded.  A live robot call (TRIMPRO/JONH VARIEDADES) always wins over
    # the durable record so corrections can repair older data.
    supplier_name = (supplier_name or "JONH VARIEDADES").strip()

    # Persist the raw supplier text and the RESOLVED source metadata.  This
    # lets a later bulk pass reproduce source code, cost, images and real
    # variations even after Bling stores only the generated descriptions.
    if (raw_description and len(raw_description) > 30) or cost is not None or johndrop_id:
        try:
            await db.product_raw.update_one(
                {"sku": sku},
                {"$set": {
                    "sku": sku,
                    "raw_title": raw_title or (raw_record or {}).get("raw_title") or "",
                    "raw_description": raw_description or (raw_record or {}).get("raw_description") or "",
                    "johndrop_id": johndrop_id,
                    "cost": cost,
                    "images": images if images is not None else (raw_record or {}).get("images") or [],
                    "supplier_name": supplier_name,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }},
                upsert=True,
            )
        except Exception as e:
            await add_log("warning", f"Falhou ao persistir raw para {sku}: {e}")

    # Track for live dashboard
    try:
        from enrichment_tracker import track as _track
        _track(sku, "queued", title=raw_title[:80])
    except Exception:
        _track = lambda *a, **k: None  # noqa: E731

    await add_log("info", f"Bling: iniciando enriquecimento para SKU {sku}")

    try:
        product = await find_bling_product_by_sku(
            sku, max_attempts=FIND_PRODUCT_MAX_ATTEMPTS if wait_for_product else 2,
        )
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
    if wait_for_product:
        full_after_sync = await _wait_for_johndrop_sync(product_id, sku)
    else:
        full_after_sync = await _fetch_bling_product_full(product_id) or product

    # Only JohnDrop's native integration writes its source ID in Observações.
    # Never overwrite the TrimPro supplier code with an old JohnDrop note when
    # a product is revisited by bulk enrichment.
    if _is_johndrop_supplier(supplier_name):
        observation_johndrop_id = _extract_johndrop_id_from_observations(full_after_sync or product)
        if observation_johndrop_id:
            if observation_johndrop_id != str(johndrop_id or ""):
                await add_log(
                    "info",
                    f"Bling: ID JohnDrop {observation_johndrop_id} lido das observações para {sku}",
                )
            johndrop_id = observation_johndrop_id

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

    # Descriptions are the shared JohnDrop/TrimPro completion contract.  Keep
    # category selection independent: a transient category API failure must not
    # discard an otherwise valid short description and complementary bullets.
    description_error: Optional[str] = None
    short_desc: str = ""
    bullets: List[str] = []
    try:
        short_desc, bullets = await asyncio.gather(
            generate_short_description(raw_title, raw_description),
            generate_bullet_points(raw_title, raw_description),
        )
        description_error = _description_contract_error(short_desc, bullets)
    except Exception as e:
        description_error = str(e)[:200]

    category_id = None
    try:
        category_id = await pick_or_create_category(raw_title, raw_description)
    except Exception as e:
        # Categoria is useful but must not make a good description disappear.
        await add_log("warning", f"Bling: categoria não pôde ser definida para {sku}: {str(e)[:160]}")

    if description_error:
        # Do not overwrite the supplier's raw description with a partial or
        # generic answer. Metadata still gets updated below, but the queue will
        # show Aguardando IA instead of incorrectly calling this a success.
        await add_log(
            "warning",
            f"Bling: descrição ainda incompleta para {sku}; aguardando IA. {description_error}",
        )
        short_desc, bullets = "", []

    # Bling renders HTML in description fields — convert newlines to <br>.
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

        # ITEM 2 — sortido/conforme estoque: não cria variações nem SKUs separados.
        # Cadastra como produto simples e avisa na descrição que é sortido.
        is_sortido = _is_sortido(raw_description)
        variations: List[str] = []
        if not is_sortido:
            variations = _parse_variations(raw_description)
            if variations:
                # ITEM 1 — confirmação de cor por visão IA antes de criar variações.
                # Uma opção marcada como ESGOTADA continua sendo uma opção real do
                # fornecedor. Ela é preservada mesmo que não apareça nas fotos e
                # recebe saldo zero quando as variações são criadas.
                parsed_quantities = _parse_variation_quantities(raw_description, variations)
                sold_out_keys = {
                    name.casefold()
                    for name, qty in parsed_quantities.items()
                    if isinstance(qty, (int, float)) and qty == 0
                }
                color_candidates = [v for v in variations if _is_color_name(v)]
                non_color = [v for v in variations if not _is_color_name(v)]
                if color_candidates:
                    # The supplier's explicit selectable list is authoritative.
                    # Vision remains an audit signal, but never removes a real
                    # listed option — otherwise no AI key/photo confirmation
                    # caused valid choices (including Branco) not to be created.
                    colors_to_confirm = [c for c in color_candidates if c.casefold() not in sold_out_keys]
                    confirmed = await _confirm_colors_by_vision(images, colors_to_confirm)
                    confirmed_set = set(confirmed)
                    rejected = [
                        c for c in colors_to_confirm
                        if _normalize_color_for_vision(c) not in confirmed_set
                    ]
                    if rejected and confirmed_set:
                        await add_log(
                            "warning",
                            f"Cor não confirmada nas fotos (revisão) para {sku}: {', '.join(rejected)}",
                        )
                        await _save_review(sku, "cor_nao_confirmada", rejected, raw_title, raw_description, images)
                variations = non_color + color_candidates
                if variations:
                    await add_log(
                        "info",
                        f"Variações detectadas para {sku}: {', '.join(variations)}",
                    )
        else:
            await add_log(
                "info",
                f"Produto {sku} é SORTIDO/conforme estoque — sem variações, SKU único.",
            )
            if short_desc:
                sortido_note = "Produto sortido: cor/modelo enviado conforme estoque (vendedor não escolhe)."
                short_desc_html = (short_desc_html + "<br><br>" + sortido_note) if short_desc_html else sortido_note
                # ``payload`` was assembled before variation analysis; update
                # it so the product receives the explicit sortido notice too.
                payload["descricaoCurta"] = short_desc_html

        update_result = await update_bling_product(
            product_id, full, payload,
            johndrop_id=johndrop_id, cost=cost, variations=variations or None,
            images=images,
            raw_title=raw_title, raw_description=raw_description,
            supplier_name=supplier_name,
        )
    except Exception as e:
        await add_log("error", f"Bling: PATCH falhou para {sku}: {e}")
        await _save_log(sku, "error", f"PATCH: {e}", product_id=product_id)
        _track(sku, "failed", error=f"patch: {e}")
        return {"ok": False, "reason": str(e)}

    if not update_result.get("ok"):
        reason = update_result.get("reason") or "patch_failed"
        await _save_log(sku, "error", reason, product_id=product_id)
        _track(sku, "failed", error=reason)
        return {"ok": False, "reason": reason, "product_id": product_id}

    if description_error:
        reason = f"Descrição aguardando IA: {description_error}"
        # A real supplier product can already exist in Bling while the AI
        # service is unavailable. Keep it visible and retryable, but never
        # present raw/partial text as a completed enrichment.
        try:
            await db.enrich_pending.update_one(
                {"sku": sku},
                {"$set": {
                    "status": "waiting_ai",
                    "product_id": product_id,
                    "needs_llm_retry": True,
                    "llm_last_error": description_error,
                    "last_error": reason,
                    "description_status": "waiting_ai",
                    "last_check": datetime.now(timezone.utc).isoformat(),
                }},
            )
        except Exception:
            pass
        await _save_log(sku, "waiting_ai", reason, product_id=product_id)
        _track(sku, "waiting_ai", product_id=product_id, error=reason)
        return {
            "ok": False,
            "reason": reason,
            "needs_ai_retry": True,
            "product_id": product_id,
        }

    # Variations belong to the original enrichment contract.  A supplier's
    # explicit option list cannot fail silently after the descriptions succeed.
    variations_created = 0
    variations_ready = 0
    variation_cost_failed = 0
    newly_created_variation_ids: set[int] = set()
    if variations:
        try:
            import bling_variations
            latest = await _fetch_bling_product_full(product_id) or full
            explicit_qty = _parse_variation_quantities(raw_description, variations)
            if explicit_qty:
                await add_log("info", f"Quantidades específicas detectadas: {explicit_qty}")
            variation_result = await bling_variations.create_variations(
                product_id, latest, variations, total_stock=0,
                parent_images=images, explicit_quantities=explicit_qty or None,
                supplier_id=update_result.get("supplier_id"),
                supplier_cost=cost,
                supplier_code=johndrop_id or sku,
            )
            variations_created = int(variation_result.get("created") or 0)
            newly_created_variation_ids = {
                int(value) for value in (variation_result.get("child_ids") or [])
                if value
            }
            # `ready` is verified by bling_variations after a POST/PATCH.  Keep
            # the fallback for older/third-party implementations of the helper.
            variations_ready = int(
                variation_result.get(
                    "ready",
                    variations_created + int(variation_result.get("skipped") or 0),
                ) or 0
            )
            if variation_result.get("supplier_cost_failed"):
                variation_cost_failed = int(variation_result.get("supplier_cost_failed") or 0)
                await add_log(
                    "warning",
                    f"Custo não aplicado em "
                    f"{variation_result['supplier_cost_failed']} variações de {sku}",
                )
        except Exception as e:
            await add_log("warning", f"Variações pós-enrich falharam para {sku}: {e}")
    elif (full.get("formato") or "").upper() == "V" and (full.get("variacoes") or []):
        await add_log(
            "info",
            f"Variações existentes de {sku}: preenchendo somente filhas sem imagem",
        )

    # New products keep the original storage-saving rule: children created in
    # this execution stay without images. Existing empty children, however,
    # are repaired from the parent's Bling gallery. Children with one or more
    # images are read and skipped by the idempotent helper.
    if (full.get("formato") or "").upper() == "V" or variations:
        try:
            import bling_variations
            filled = await bling_variations.fill_empty_variation_images(
                product_id,
                await _fetch_bling_product_full(product_id) or full,
                exclude_child_ids=newly_created_variation_ids,
            )
            if filled:
                await add_log(
                    "success",
                    f"Imagens do pai aplicadas em {filled} variações vazias de {sku}",
                )
        except Exception as image_exc:
            await add_log(
                "warning",
                f"Imagens de variações vazias não aplicadas para {sku}: {image_exc}",
            )

    issues = _completion_issues(
        category_id=category_id,
        current=full,
        supplier_ok=bool(update_result.get("supplier_ok")),
        supplier_reason=update_result.get("supplier_reason") or "",
        expected_cost=cost,
        supplier_cost_ok=bool(update_result.get("supplier_cost_ok")),
        expected_variations=len(variations),
        ready_variations=variations_ready,
    )
    if variation_cost_failed:
        issues.append(f"preço de custo ausente em {variation_cost_failed} variações")
    if issues:
        reason = "Revisão necessária: " + "; ".join(issues)
        try:
            await db.enrich_pending.update_one(
                {"sku": sku},
                {"$set": {
                    "status": "needs_review",
                    "product_id": product_id,
                    "last_error": reason,
                    "completion_issues": issues,
                    "description_status": "complete",
                    "description_bullets": len(bullets),
                    "last_check": datetime.now(timezone.utc).isoformat(),
                }},
            )
        except Exception:
            pass
        await _save_log(
            sku, "needs_review", reason, product_id=product_id,
            short_description=short_desc, bullets=bullets, category_id=category_id,
            johndrop_id=johndrop_id, cost=cost, variations=variations,
        )
        _track(sku, "needs_review", product_id=product_id, error=reason)
        return {
            "ok": False,
            "reason": reason,
            "needs_review": True,
            "product_id": product_id,
        }

    await add_log(
        "success",
        f"Bling enriquecido: {sku} (descrição curta + {len(bullets)} bullets; cat={category_id})",
    )
    await _save_log(
        sku, "success", "enriquecido",
        product_id=product_id,
        short_description=short_desc,
        bullets=bullets,
        category_id=category_id,
        johndrop_id=johndrop_id,
        cost=cost,
        variations=variations,
    )
    # Cache only products that completed every original enrichment field.
    await _upsert_enriched_cache(product_id, sku)
    try:
        await db.enrich_pending.update_one(
            {"sku": sku},
            {"$set": {
                "status": "done",
                "product_id": product_id,
                "description_status": "complete",
                "description_bullets": len(bullets),
                "finished_at": datetime.now(timezone.utc).isoformat(),
            }, "$unset": {
                "needs_llm_retry": "",
                "llm_last_error": "",
                "last_error": "",
                "completion_issues": "",
            }},
        )
    except Exception:
        pass
    _track(sku, "done", product_id=product_id,
           variations_detected=len(variations) if variations else 0,
           variations_created=variations_created)
    return {
        "ok": True,
        "product_id": product_id,
        "category_id": category_id,
        "description_bullets": len(bullets),
        "variations_detected": len(variations) if variations else 0,
        "variations_created": variations_created,
    }


def _is_johndrop_source_name(value: object) -> bool:
    """Return whether a source label belongs to the JohnDrop stock flow."""
    text = str(value or "").casefold()
    return "johndrop" in text or "jonh" in text or "jonh variedades" in text


async def run_post_enrichment_actions(
    sku: str,
    result: dict,
    supplier_name: Optional[str] = None,
    stock_snapshot: Optional[dict] = None,
) -> dict:
    """Run the same post-enrichment actions for automatic, manual and bulk flows.

    The worker historically performed these actions itself. Keeping them here
    makes the panel buttons follow the exact same rules without changing the
    supplier separation: only JohnDrop products receive the immediate supplier
    stock/price reconciliation. Image archiving is queued for every successful
    enrichment.
    """
    if not result.get("ok"):
        return {"stock_sync": None, "stock_snapshot": stock_snapshot or {}}

    product_id = result.get("product_id")
    image_result = {"queued": False, "error": None}
    try:
        import image_maintenance
        if product_id:
            await image_maintenance.enqueue_product(product_id, sku)
            image_result["queued"] = True
    except Exception as exc:
        image_result["error"] = str(exc)[:240]
        await add_log("warning", f"Arquivamento de imagens pós-enrich falhou para {sku}: {exc}")

    source = supplier_name
    if source is None:
        try:
            raw_doc = await db.product_raw.find_one({"sku": sku}, {"_id": 0, "supplier_name": 1, "johndrop_id": 1})
            source = (raw_doc or {}).get("supplier_name")
            if not source and (raw_doc or {}).get("johndrop_id"):
                source = "JONH VARIEDADES"
        except Exception:
            source = "JONH VARIEDADES"

    state = stock_snapshot if stock_snapshot is not None else {}
    stock_result = None
    if _is_johndrop_source_name(source):
        try:
            import stock_sync
            import stock_sync_bot

            if not state.get("loaded"):
                state.update(await stock_sync_bot.collect_supplier_items())
                state["loaded"] = True
            wanted = (sku or "").strip().casefold()
            items = [
                item for item in (state.get("items") or [])
                if (item.get("sku") or "").strip().casefold() == wanted
            ]
            if not items:
                stock_result = {"sku": sku, "error": "sku_nao_encontrado_no_catalogo_johndrop"}
            else:
                summary = await stock_sync.run_sync(items)
                reports = summary.get("reports") or []
                stock_result = {
                    "sku": sku,
                    "catalog_count": state.get("catalog_count"),
                    "alerts_count": state.get("alerts_count"),
                    "report": reports[0] if reports else None,
                    "stock_updates": summary.get("stock_updates", 0),
                    "price_updates": summary.get("price_updates", 0),
                    "error": None,
                }
        except Exception as exc:
            state["loaded"] = True
            stock_result = {"sku": sku, "error": f"aplicacao_estoque: {str(exc)[:240]}"}

    return {
        "stock_sync": stock_result,
        "stock_snapshot": state,
        "image_archive": image_result,
    }


async def get_enrichment_logs(limit: int = 100) -> list:
    cur = db.bling_enrichment_logs.find({}, {"_id": 0}).sort("created_at", -1).limit(limit)
    rows = await cur.to_list(limit)
    # Do not display a legacy description-only result as "Concluído". Keep
    # the original row intact in Mongo; this is a safe presentation migration.
    for row in rows:
        if (
            row.get("status") == "success"
            and row.get("completion_contract") != ENRICHMENT_CONTRACT_VERSION
        ):
            row["status"] = "needs_review"
            row["message"] = f"Verificação completa pendente: {row.get('message') or 'resultado anterior'}"
    return rows


async def get_enrichment_stats() -> dict:
    total = await db.bling_enrichment_logs.count_documents({})
    success = await db.bling_enrichment_logs.count_documents({
        "status": "success",
        "completion_contract": ENRICHMENT_CONTRACT_VERSION,
    })
    errors = await db.bling_enrichment_logs.count_documents({"status": "error"})
    not_found = await db.bling_enrichment_logs.count_documents({"status": "not_found"})
    waiting_ai = await db.bling_enrichment_logs.count_documents({"status": "waiting_ai"})
    needs_review = await db.bling_enrichment_logs.count_documents({"status": "needs_review"})
    legacy_success = await db.bling_enrichment_logs.count_documents({
        "status": "success",
        "completion_contract": {"$ne": ENRICHMENT_CONTRACT_VERSION},
    })
    return {
        "total": total,
        "success": success,
        "errors": errors,
        "not_found": not_found,
        "waiting_ai": waiting_ai,
        "needs_review": needs_review + legacy_success,
    }
