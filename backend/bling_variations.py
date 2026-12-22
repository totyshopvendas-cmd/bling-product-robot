"""Bling product variations creator (FINAL — TotyShop manual compliant).

Uses PATCH /produtos/{id} with formato="V" + actionEstoque="Z" + variacoes[] —
the only flow Bling actually accepts for converting a Simple product into a
Variation parent.

Flow per the manual:
  1. PATCH parent: formato=V, actionEstoque=Z (zera estoque antigo), variacoes=[...]
  2. After variations exist, distribute total stock equally between them (Regra Balanceada)

Designed to FAIL SAFELY — main enrichment is never undone if this throws.
"""
import re
import unicodedata
from typing import List, Optional

import bling_service
from robot_service import add_log


SIZE_HINTS = re.compile(
    r"^(pp|p|m|g|gg|xg|xs|s|l|xl|xxl|\d+\s*(?:ml|l|g|kg|cm|mm)?)$",
    re.IGNORECASE,
)


# Short-form abbreviations for variation codes (parent_sku + "-" + abbr)
COLOR_ABBR = {
    "preto": "PR", "branco": "BR", "azul": "AZ", "vermelho": "VM", "verde": "VD",
    "amarelo": "AM", "rosa": "RS", "roxo": "RX", "laranja": "LR", "cinza": "CZ",
    "marrom": "MR", "bege": "BG", "dourado": "DR", "prata": "PT", "vinho": "VH",
}


def _abbr(name: str) -> str:
    key = name.lower().strip()
    if key in COLOR_ABBR:
        return COLOR_ABBR[key]
    letters = re.sub(r"[^A-Za-z]", "", name).upper()
    return letters[:2] if len(letters) >= 2 else (letters or "VA")


def _attribute_kind(name: str) -> str:
    return "Tamanho" if SIZE_HINTS.match(name.strip()) else "Cor"


def _variation_key(name: str) -> str:
    """Normalise a variation label for matching supplier text to Bling data."""
    # Bling returns labels such as ``Cor:Branco`` while the JohnDrop description
    # contains just ``Branco``.
    label = (name or "").split(":", 1)[-1]
    return re.sub(r"\s+", " ", label).strip().casefold()


_COLOR_URL_ALIASES = {
    "preto": ("preto", "preta", "black", "negro", "negra"),
    "preta": ("preto", "preta", "black", "negro", "negra"),
    "branco": ("branco", "branca", "white", "offwhite"),
    "branca": ("branco", "branca", "white", "offwhite"),
    "azul": ("azul", "blue", "navy", "marinho"),
    "vermelho": ("vermelho", "vermelha", "red", "rubi"),
    "vermelha": ("vermelho", "vermelha", "red", "rubi"),
    "verde": ("verde", "green", "oliva", "musgo", "menta"),
    "amarelo": ("amarelo", "amarela", "yellow", "mostarda"),
    "amarela": ("amarelo", "amarela", "yellow", "mostarda"),
    "rosa": ("rosa", "pink", "rose"),
    "roxo": ("roxo", "roxa", "purple", "violeta", "lilas"),
    "roxa": ("roxo", "roxa", "purple", "violeta", "lilas"),
    "lilas": ("lilas", "roxo", "roxa", "lavender"),
    "laranja": ("laranja", "orange", "coral"),
    "cinza": ("cinza", "gray", "grey", "chumbo", "grafite"),
    "marrom": ("marrom", "brown", "cafe", "chocolate", "caramelo"),
    "bege": ("bege", "beige", "nude", "areia", "creme"),
    "dourado": ("dourado", "dourada", "gold", "ouro"),
    "dourada": ("dourado", "dourada", "gold", "ouro"),
    "prata": ("prata", "silver", "inox", "cromado"),
    "vinho": ("vinho", "bordo", "burgundy", "marsala"),
    "transparente": ("transparente", "clear", "cristal"),
}


def _ascii_tokens(text: str) -> List[str]:
    folded = unicodedata.normalize("NFKD", text or "")
    plain = "".join(ch for ch in folded if not unicodedata.combining(ch)).lower()
    return [tok for tok in re.split(r"[^a-z0-9]+", plain) if tok]


def _image_color_matches(variation_name: str, image_url: str) -> bool:
    """Return True only when an image filename/path explicitly names the color."""
    tokens = _ascii_tokens(_variation_key(variation_name))
    if not tokens:
        return False
    path = (image_url or "").split("?", 1)[0].split("#", 1)[0]
    url_tokens = set(_ascii_tokens(path.rsplit("/", 1)[-1]))
    if not url_tokens:
        return False
    expanded = []
    for token in tokens:
        aliases = _COLOR_URL_ALIASES.get(token)
        expanded.append(set(aliases) if aliases else {token})
    return all(bool(url_tokens & group) for group in expanded)


def _image_plan_for_variations(
    variation_names: List[str], image_urls: List[str],
) -> tuple[dict[str, List[str]], List[str]]:
    """Build {variation name: matching URLs} without guessing or duplicating.

    A generic filename is not enough evidence to associate a photo with a
    variation. In that case the variation remains without a child gallery;
    the parent remains the single source of the product gallery.
    """
    unique_urls = list(dict.fromkeys(u for u in (image_urls or []) if u))
    plan: dict[str, List[str]] = {}
    fallback: List[str] = []
    for name in variation_names:
        matched = [u for u in unique_urls if _image_color_matches(name, u)]
        if matched:
            plan[name] = matched[:12]
        else:
            plan[name] = []
            fallback.append(name)
    return plan, fallback


def _build_stock_plan(
    total_stock: int, variation_names: List[str], explicit_quantities: Optional[dict] = None,
) -> dict:
    """Return the absolute stock that each child variation must receive.

    An explicit value always wins. In particular, ``Cinza Escuro (ESGOTADO)``
    becomes ``{"Cinza Escuro": 0}``, so the child is created and intentionally
    receives zero units. The stock left after explicit values is divided only
    among the other children.
    """
    explicit: dict = {}
    for name, qty in (explicit_quantities or {}).items():
        try:
            explicit[_variation_key(name)] = max(0, int(qty))
        except (TypeError, ValueError):
            continue

    plan: dict = {}
    remaining: List[str] = []
    explicit_total = 0
    for name in variation_names:
        key = _variation_key(name)
        if key in explicit:
            plan[name] = explicit[key]
            explicit_total += explicit[key]
        else:
            remaining.append(name)

    available = max(0, int(total_stock or 0) - explicit_total)
    if remaining:
        each, remainder = divmod(available, len(remaining))
        for index, name in enumerate(remaining):
            plan[name] = each + (1 if index < remainder else 0)
    return plan


async def create_variations(
    parent_id: int,
    parent_current: Optional[dict],
    variations: List[str],
    total_stock: int = 0,
    parent_images: Optional[List[str]] = None,
    explicit_quantities: Optional[dict] = None,
) -> dict:
    """Create variations on a Bling parent. Single PATCH call.

    Returns {created, skipped, ready, per_child_stock}. ``ready`` is the
    verified total among the requested options: newly created children plus
    children that were already present before an idempotent retry.

    ``parent_images`` is retained only for API compatibility. Images must remain
    exclusively on the parent or simple product, so this function never copies
    or inherits the parent's gallery onto variation children.

    If `explicit_quantities` is given (e.g. {"Rosa": 5, "Azul": 3}), each variation
    receives its specified amount. Variations not in the dict receive the equal
    split of remaining stock (Regra de Distribuição Balanceada).
    """
    if not variations:
        return {"created": 0, "skipped": 0, "ready": 0, "per_child_stock": 0}

    # Fetch current parent state (we need name, code, price)
    if not parent_current:
        r = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
        if r.status_code >= 400:
            await add_log("warning", f"Variações pid={parent_id}: produto não encontrado")
            return {"created": 0, "skipped": 0, "ready": 0, "per_child_stock": 0}
        parent_current = (r.json() or {}).get("data") or {}

    parent_name = (parent_current.get("nome") or "").strip()
    parent_sku = (parent_current.get("codigo") or "").strip()
    parent_price = parent_current.get("preco") or 0
    if not parent_sku:
        return {"created": 0, "skipped": 0, "ready": 0, "per_child_stock": 0}

    # cloneInfo=False keeps the gallery only on the parent. Copy the remaining
    # catalog fields explicitly so children do not lose the parent's details.
    inherited_fields = (
        "descricaoCurta", "descricaoComplementar", "marca", "condicao",
        "tipoProducao", "gtin", "gtinEmbalagem", "categoria", "unidade",
        "pesoLiquido", "pesoBruto", "larguraProduto", "alturaProduto",
        "profundidadeProduto", "volumes", "itensPorCaixa", "garantia",
        "origem",
    )
    parent_info = {
        key: parent_current[key]
        for key in inherited_fields
        if key in parent_current and parent_current[key] not in (None, "", [])
    }

    # READ parent's CURRENT stock so we can redistribute when total_stock isn't given.
    # Important: JohnDrop syncs the product to Bling in TWO phases — the product
    # data first (which lets us find it), and the stock saldo a few moments later.
    # If we PATCH formato=V before stock arrives, actionEstoque="Z" zeros it and
    # we permanently lose the count.
    #
    # Solution: poll /estoques/saldos with backoff for up to ~60 seconds. Only
    # proceed once we've captured a real number (or definitively given up).
    if not total_stock or total_stock <= 0:
        total_stock = await _read_parent_stock_with_retry(parent_id, parent_current)
        await add_log(
            "info",
            f"Variações pid={parent_id}: estoque capturado do pai = {total_stock} "
            f"(será dividido entre {len(variations)} variações)",
        )

    # Build variation list. The user wants Bling to receive per-variation codes
    # like `<parent_sku>-<sigla>` (ex: SUPORTE-AZ for Azul, SUPORTE-VD for Verde).
    # We derive a deterministic 2-letter abbreviation from the variation name so
    # the codes are stable across re-runs.
    existing_names = set()
    for v in (parent_current.get("variacoes") or []):
        nome_var = (v.get("variacao") or {}).get("nome") or ""
        if nome_var:
            existing_names.add(nome_var.strip().lower())

    new_vars: List[dict] = []
    # Keep the supplier-facing option name alongside the API payload. The Bling
    # response may omit ``nomeVariacao``, so this gives us a reliable fallback
    # for assigning stock to the correct child in request order.
    new_names: List[str] = []
    skipped = 0
    for raw_name in variations:
        clean = (raw_name or "").strip()
        if not clean:
            continue
        kind = _attribute_kind(clean)
        var_label = f"{kind}:{clean}"
        if var_label.lower() in existing_names:
            skipped += 1
            continue
        sigla = _variation_sigla(clean)
        child_sku = f"{parent_sku}-{sigla}" if parent_sku else ""
        new_names.append(clean)
        new_vars.append({
            **parent_info,
            "nome": f"{parent_name} {clean}"[:120],
            "codigo": child_sku,
            "preco": float(parent_price) if parent_price else 0.0,
            "tipo": "P",
            "situacao": "A",  # toggle "Situação do produto" ATIVO
            "formato": "S",
            "variacao": {
                "nome": var_label,
                # cloneInfo=False keeps images only on the parent so Bling does
                # not duplicate the gallery across every variation child.
                "produtoPai": {"cloneInfo": False},
            },
        })

    if not new_vars:
        return {
            "created": 0,
            "skipped": skipped,
            "ready": skipped,
            "per_child_stock": 0,
        }

    # Single PATCH — formato change + variations in one shot
    is_already_v = (parent_current.get("formato") or "").upper() == "V"
    payload: dict = {"variacoes": new_vars}
    if not is_already_v:
        payload["formato"] = "V"
        payload["actionEstoque"] = "Z"  # Z = zera estoque antigo do simples

    try:
        resp = await bling_service.bling_request(
            "PATCH", f"/produtos/{parent_id}", json=payload,
        )
    except Exception as e:
        await add_log("warning", f"Variações pid={parent_id}: erro de rede — {e}")
        return {"created": 0, "skipped": skipped, "ready": skipped, "per_child_stock": 0}

    if resp.status_code >= 400:
        await add_log(
            "warning",
            f"Variações pid={parent_id}: Bling rejeitou (HTTP {resp.status_code}) — {resp.text[:500]}",
        )
        return {"created": 0, "skipped": skipped, "ready": skipped, "per_child_stock": 0}

    saved: List[dict] = []
    try:
        body = resp.json() or {}
        saved = ((body.get("data") or {}).get("variations") or {}).get("saved") or []
    except Exception:
        # A successful HTTP response without JSON is not enough evidence to
        # count children as ready. The parent read below is the source of truth.
        saved = []

    # Resolve each newly saved child to the exact option name found in the
    # supplier description. ``nomeVariacao`` is preferred, and request order
    # is only a fallback for Bling responses that return child IDs alone.
    name_to_id: dict = {}
    saved_ids: List[int] = []
    for index, item in enumerate(saved):
        sid = item.get("id")
        if not sid:
            continue
        saved_ids.append(sid)
        response_name = item.get("nomeVariacao") or item.get("variacao") or ""
        for label in (response_name, new_names[index] if index < len(new_names) else ""):
            key = _variation_key(label)
            if key:
                name_to_id[key] = sid

    # A few Bling responses acknowledge the PATCH but omit variation names or
    # all ``saved`` entries. Re-read the parent whenever the response did not
    # prove every requested child exists; never mark an unverified child ready.
    target_keys = {_variation_key(name) for name in new_names}
    if not target_keys.issubset(name_to_id):
        try:
            refreshed_response = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
            if refreshed_response.status_code < 400:
                refreshed = (refreshed_response.json() or {}).get("data") or {}
                for child in refreshed.get("variacoes") or []:
                    sid = child.get("id")
                    label = ((child.get("variacao") or {}).get("nome") or "")
                    key = _variation_key(label)
                    if sid and key in target_keys:
                        name_to_id[key] = sid
        except Exception:
            pass

    # A child is counted only after an ID is confirmed. This makes retries
    # idempotent and prevents a 200/PATCH acknowledgement from becoming a false
    # "done" outcome when Bling did not actually create all variations.
    child_names = [name for name in new_names if _variation_key(name) in name_to_id]
    created = len(child_names)
    ready = skipped + created
    saved_ids = list(dict.fromkeys(
        name_to_id[_variation_key(name)] for name in child_names
    ))

    # Build a complete absolute-stock plan. E.g. with total=12, Branco and
    # Cinza Escuro (ESGOTADO), it produces Branco=12 and Cinza Escuro=0.
    stock_by_variation = _build_stock_plan(total_stock, child_names, explicit_quantities)
    per_child = 0
    if stock_by_variation:
        per_child = min(stock_by_variation.values())
        for name, qty in stock_by_variation.items():
            await _set_children_stock([name_to_id[_variation_key(name)]], qty)
    elif saved_ids:
        await add_log(
            "warning",
            f"Variações pid={parent_id}: Bling não retornou IDs suficientes para distribuir estoque",
        )

    # After distributing, ZERO the parent's stock — Bling tracks parent + children
    # as separate totals. If we don't zero the parent, the dashboard shows DOUBLE.
    if stock_by_variation and total_stock and total_stock > 0:
        dep_id = await _get_default_deposito_id()
        if dep_id:
            try:
                await bling_service.bling_request(
                    "POST", "/estoques",
                    json={
                        "produto": {"id": parent_id},
                        "deposito": {"id": dep_id},
                        "operacao": "B",
                        "quantidade": 0,
                        "observacoes": "Pai zerado — estoque vive nas variações",
                    },
                )
            except Exception:
                pass

    # Keep images exclusively on the parent product. Copying or cloning the
    # parent gallery onto every child caused repeated images in Bling.
    _ = parent_images

    flat = ", ".join(variations[:6]) + ("…" if len(variations) > 6 else "")
    await add_log(
        "success",
        f"Variações criadas pid={parent_id}: {created} ({flat}) — estoque/variação: {per_child}",
    )
    return {
        "created": created,
        "skipped": skipped,
        "ready": ready,
        "per_child_stock": per_child,
        "child_ids": saved_ids,
    }


_DEPOSITO_CACHE: dict = {"id": None, "checked": False}


# Map of common Portuguese color names → 2-letter abbreviations
_SIGLA_MAP = {
    "azul": "AZ", "amarelo": "AM", "amarela": "AM",
    "branco": "BR", "branca": "BR",
    "preto": "PT", "preta": "PT",
    "verde": "VD",
    "vermelho": "VM", "vermelha": "VM",
    "rosa": "RS", "roxo": "RX", "roxa": "RX",
    "laranja": "LJ", "marrom": "MR",
    "cinza": "CZ", "prata": "PR", "dourado": "DR", "dourada": "DR",
    "bege": "BG", "lilas": "LL", "ciano": "CN",
    # Sizes
    "pequeno": "P", "pequena": "P",
    "medio": "M", "media": "M", "médio": "M", "média": "M",
    "grande": "G",
    "pp": "PP", "p": "P", "m": "M", "g": "G", "gg": "GG", "xg": "XG", "xgg": "XGG",
    # Voltage
    "110v": "110", "220v": "220", "bivolt": "BV",
}


def _variation_sigla(name: str) -> str:
    """Return a 2-char abbreviation for a variation name.

    Examples:
      Azul → AZ, Verde → VD, Branco → BR, Pequeno → P, 110v → 110.
    For unknown names, takes first 2 alphanumeric chars uppercase.
    """
    clean = (name or "").strip().lower()
    if not clean:
        return "XX"
    # Exact match first
    if clean in _SIGLA_MAP:
        return _SIGLA_MAP[clean]
    # Strip common suffixes/prefixes
    for k, v in _SIGLA_MAP.items():
        if clean.startswith(k) or clean.endswith(k):
            return v
    # Fallback: first 2 alphanumeric uppercase
    alnum = "".join(c for c in clean if c.isalnum())
    return (alnum[:2] or "XX").upper()


async def _read_parent_stock_with_retry(
    parent_id: int, parent_current: Optional[dict] = None,
    max_attempts: int = 6, delay_s: float = 10.0,
) -> int:
    """Read parent product's current stock from Bling with retry/backoff.

    JohnDrop pushes the product to Bling, then a few moments later pushes the
    stock saldo (separate API call inside JohnDrop). We poll
    `/estoques/saldos` until we either capture a real positive value or exhaust
    `max_attempts × delay_s` seconds.

    Returns the captured quantity (0 if nothing arrived in time)."""
    import asyncio as _asyncio

    async def _try_saldos() -> int:
        try:
            sr = await bling_service.bling_request(
                "GET", "/estoques/saldos", params={"idsProdutos[]": parent_id},
            )
            if sr.status_code >= 400:
                return 0
            rows = (sr.json() or {}).get("data") or []
            if not rows:
                return 0
            v = rows[0].get("saldoVirtualTotal") or rows[0].get("saldoFisicoTotal") or 0
            return int(v) if v else 0
        except Exception:
            return 0

    # Quick first read — many products already have stock at this point
    qty = await _try_saldos()
    if qty > 0:
        return qty

    # Embedded fallback (sometimes stock comes inside GET /produtos but not saldos)
    if parent_current:
        est = parent_current.get("estoque") or {}
        captured = est.get("saldoVirtualTotal") or est.get("saldoFisicoTotal") or 0
        try:
            qty = int(captured) if captured else 0
        except (TypeError, ValueError):
            qty = 0
        if qty > 0:
            return qty

    # Poll with backoff — JohnDrop sync can lag up to ~45s after product creation
    for attempt in range(1, max_attempts + 1):
        await add_log(
            "info",
            f"Estoque ainda 0 — aguardando {delay_s:.0f}s pelo sync "
            f"JohnDrop→Bling (tentativa {attempt}/{max_attempts})",
        )
        await _asyncio.sleep(delay_s)
        qty = await _try_saldos()
        if qty > 0:
            await add_log("info", f"Estoque sincronizado: {qty} unidades capturadas")
            return qty
    await add_log(
        "warning",
        f"Estoque do pai pid={parent_id} permaneceu 0 após {max_attempts * delay_s:.0f}s "
        "— variações serão criadas com 0 unidades.",
    )
    return 0


async def _get_default_deposito_id() -> Optional[int]:
    """Cache the default warehouse (depósito padrão) id from Bling."""
    if _DEPOSITO_CACHE["checked"]:
        return _DEPOSITO_CACHE["id"]
    try:
        r = await bling_service.bling_request("GET", "/depositos")
        items = (r.json() or {}).get("data") or []
        for d in items:
            if d.get("padrao"):
                _DEPOSITO_CACHE["id"] = d.get("id")
                break
        if not _DEPOSITO_CACHE["id"] and items:
            _DEPOSITO_CACHE["id"] = items[0].get("id")
    except Exception:
        pass
    _DEPOSITO_CACHE["checked"] = True
    return _DEPOSITO_CACHE["id"]


async def _set_children_stock(child_ids: List[int], qty: int) -> None:
    """Set each child variation's stock to absolute `qty` via POST /estoques.

    Accepts qty=0 to explicitly mark out-of-stock variations (per TotyShop manual:
    variações esgotadas devem ser criadas com saldo zero).

    The PATCH /produtos/{id} endpoint silently ignores stock updates on variations
    (Bling returns 200 but doesn't persist). Must use the dedicated /estoques
    endpoint with operacao="B" (Balanço = define saldo absoluto).
    """
    if not child_ids or qty < 0:
        return
    dep_id = await _get_default_deposito_id()
    if not dep_id:
        await add_log("warning", "Estoque não distribuído: depósito padrão não encontrado")
        return
    ok = 0
    for cid in child_ids:
        try:
            r = await bling_service.bling_request(
                "POST", "/estoques",
                json={
                    "produto": {"id": cid},
                    "deposito": {"id": dep_id},
                    "operacao": "B",
                    "quantidade": qty,
                    "observacoes": "Distribuição balanceada (Regra TotyShop)",
                },
            )
            if r.status_code < 400:
                ok += 1
        except Exception:
            continue
    if ok:
        await add_log("info", f"Estoque definido: {ok}/{len(child_ids)} variações × {qty} unidades")


async def _copy_images_to_children(
    child_ids: List[int],
    image_urls: List[str],
    images_by_child: Optional[dict[int, List[str]]] = None,
) -> int:
    """Copy images only to children that are currently empty.

    This is intentionally append-free: a GET is performed before each PATCH,
    and any child with at least one internal or external image is skipped.
    """
    def _dedupe_urls(urls: List[str]) -> List[str]:
        seen: set = set()
        out: List[str] = []
        for u in urls or []:
            if not u or u.startswith(("data:", "blob:")):
                continue
            key = u.split("?")[0].split("#")[0].rsplit("/", 1)[-1] or u
            if key not in seen:
                seen.add(key)
                out.append(u)
        return out[:12]

    dedup_urls = _dedupe_urls(image_urls or [])
    if not child_ids:
        return 0
    ok = 0
    skipped_existing = 0
    failures: List[str] = []
    for cid in child_ids:
        try:
            if images_by_child is not None:
                raw_child_urls = images_by_child.get(cid) or []
            else:
                raw_child_urls = dedup_urls
            child_urls = _dedupe_urls(raw_child_urls)
            if not child_urls:
                continue

            # Idempotency guard: check whether the child already has images in
            # Bling before sending PATCH, because Bling appends imagensURL.
            check = await bling_service.bling_request("GET", f"/produtos/{cid}")
            if check.status_code >= 400:
                failures.append(f"{cid}:GET_HTTP{check.status_code}")
                continue
            existing_data = (check.json() or {}).get("data") or {}
            existing_imgs = (existing_data.get("midia") or {}).get("imagens") or {}
            existing_count = len(existing_imgs.get("internas") or []) + len(existing_imgs.get("externas") or [])
            if existing_count > 0:
                skipped_existing += 1
                continue

            child_payload_imgs = [{"link": u} for u in child_urls]
            r = await bling_service.bling_request(
                "PATCH", f"/produtos/{cid}",
                json={"midia": {"imagens": {"imagensURL": child_payload_imgs}}},
            )
            if r.status_code < 400:
                verify = await bling_service.bling_request("GET", f"/produtos/{cid}")
                if verify.status_code >= 400:
                    failures.append(f"{cid}:VERIFY_HTTP{verify.status_code}")
                    continue
                verified_data = (verify.json() or {}).get("data") or {}
                verified_imgs = (verified_data.get("midia") or {}).get("imagens") or {}
                verified_count = len(verified_imgs.get("internas") or []) + len(verified_imgs.get("externas") or [])
                if verified_count > 0:
                    ok += 1
                else:
                    failures.append(f"{cid}:VERIFY_EMPTY")
            else:
                failures.append(f"{cid}:HTTP{r.status_code}")
        except Exception as e:
            failures.append(f"{cid}:{type(e).__name__}")
    if ok:
        await add_log(
            "info",
            f"Imagens replicadas em {ok}/{len(child_ids)} variações (sem duplicação)",
        )
    if skipped_existing:
        await add_log(
            "info",
            f"Replicação de imagens pulada em {skipped_existing}/{len(child_ids)} variações "
            "que já possuem imagens no Bling (evita duplicação de armazenamento).",
        )
    if failures:
        await add_log(
            "warning",
            f"Replicação de imagens falhou em {len(failures)}/{len(child_ids)} "
            f"variações: {', '.join(failures[:5])}",
        )
    return ok


async def _sync_images_to_empty_children(
    parent_id: int,
    parent_current: Optional[dict],
    child_name_to_id: dict[str, int],
) -> int:
    """Copy only color-matched parent images onto empty child variations."""
    if not child_name_to_id:
        return 0
    urls_to_copy: List[str] = []
    try:
        r = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
        if r.status_code < 400:
            refreshed = (r.json() or {}).get("data") or {}
            imgs = (refreshed.get("midia") or {}).get("imagens") or {}
            internal = [(i.get("link") or "") for i in (imgs.get("internas") or []) if i.get("link")]
            external = [(i.get("link") or "") for i in (imgs.get("externas") or []) if i.get("link")]
            if internal:
                urls_to_copy = internal[:12]
            elif external:
                urls_to_copy = external[:12]
    except Exception:
        imgs = ((parent_current or {}).get("midia") or {}).get("imagens") or {}
        internal = [(i.get("link") or "") for i in (imgs.get("internas") or []) if i.get("link")]
        external = [(i.get("link") or "") for i in (imgs.get("externas") or []) if i.get("link")]
        urls_to_copy = (internal or external)[:12]

    if not urls_to_copy:
        return 0

    child_names = list(child_name_to_id.keys())
    image_plan, fallback_names = _image_plan_for_variations(child_names, urls_to_copy)
    by_child: dict[int, List[str]] = {}
    ordered_ids: List[int] = []
    for name in child_names:
        cid = child_name_to_id.get(name)
        plan_urls = image_plan.get(name) or []
        if cid and plan_urls:
            by_child[cid] = plan_urls
            if cid not in ordered_ids:
                ordered_ids.append(cid)

    if fallback_names:
        await add_log(
            "info",
            f"Imagem por cor não identificada para: {', '.join(fallback_names[:8])}. "
            "Nenhuma imagem foi atribuída a essas variações para evitar repetição.",
        )
    if not ordered_ids:
        return 0
    return await _copy_images_to_children(ordered_ids, urls_to_copy, images_by_child=by_child)


async def fill_empty_variation_images(
    parent_id: int,
    parent_current: Optional[dict] = None,
    exclude_child_ids: Optional[set[int]] = None,
) -> int:
    """Fill only empty existing children with confidently matched Bling photos."""
    cur = parent_current
    if not cur or not cur.get("variacoes"):
        try:
            r = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
            if r.status_code < 400:
                cur = (r.json() or {}).get("data") or {}
        except Exception:
            return 0
    child_map: dict[str, int] = {}
    excluded = {int(value) for value in (exclude_child_ids or set())}
    for v in ((cur or {}).get("variacoes") or []):
        vid = v.get("id")
        vname = ((v.get("variacao") or {}).get("nome") or "").strip()
        if vid and int(vid) not in excluded:
            child_map[vname or str(vid)] = int(vid)
    if not child_map:
        return 0
    return await _sync_images_to_empty_children(parent_id, cur, child_map)


async def redistribute_all_variation_stocks(max_items: int = 100) -> dict:
    """Scan Bling for variation parents (formato=V) where children have 0 stock
    while parent has stock. Redistribute from parent to children equally.
    Used to fix products cadastrated before the stock fix landed."""
    import asyncio as _asyncio
    fixed = 0
    scanned = 0
    pagina = 1
    while scanned < max_items and pagina < 20:
        r = await bling_service.bling_request("GET", "/produtos", params={"pagina": pagina, "limite": 50})
        if r.status_code >= 400:
            break
        items = (r.json() or {}).get("data") or []
        if not items:
            break
        for it in items:
            scanned += 1
            pid = it.get("id")
            if not pid:
                continue
            # Read full
            full = await bling_service.bling_request("GET", f"/produtos/{pid}")
            if full.status_code >= 400:
                continue
            data = (full.json() or {}).get("data") or {}
            if (data.get("formato") or "").upper() != "V":
                continue
            children = data.get("variacoes") or []
            if not children:
                continue
            # Get parent stock via /saldos
            sr = await bling_service.bling_request("GET", "/estoques/saldos", params={"idsProdutos[]": pid})
            total = 0
            rows = (sr.json() or {}).get("data") or [] if sr.status_code < 400 else []
            if rows:
                total = int(rows[0].get("saldoVirtualTotal") or 0)
            if total <= 0:
                continue
            # Distribute
            dep_id = await _get_default_deposito_id()
            if not dep_id:
                continue
            per_child = total // len(children)
            remainder = total - per_child * len(children)
            for i, v in enumerate(children):
                cid = v.get("id")
                if not cid:
                    continue
                qty = per_child + (1 if i < remainder else 0)
                await bling_service.bling_request("POST", "/estoques", json={
                    "produto": {"id": cid}, "deposito": {"id": dep_id},
                    "operacao": "B", "quantidade": qty,
                    "observacoes": "Redistribuição em lote",
                })
            # Zero parent
            await bling_service.bling_request("POST", "/estoques", json={
                "produto": {"id": pid}, "deposito": {"id": dep_id},
                "operacao": "B", "quantidade": 0,
                "observacoes": "Pai zerado pós-distribuição",
            })
            fixed += 1
            await _asyncio.sleep(0.3)
        pagina += 1
    return {"ok": True, "scanned": scanned, "fixed": fixed}


async def fix_existing_variations(parent_id: int) -> dict:
    """Read existing variations of a parent and report their state.

    Note: the manual UI trick "disable cloneInfo, save, re-enable, save" to
    materialize per-variation thumbnails CANNOT be replicated via Bling API.
    Variations created via API still inherit parent images via cloneInfo on the
    detail screen. For per-variation thumbnails in the LIST view, the user must
    perform the toggle manually in the Bling UI.

    This function exists so the UI can show how many children a parent has.
    """
    r = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
    if r.status_code >= 400:
        return {"ok": False, "reason": "produto não encontrado"}
    parent = (r.json() or {}).get("data") or {}
    children = parent.get("variacoes") or []
    return {
        "ok": True, "fixed": 0, "failed": 0, "total": len(children),
        "note": "Para materializar thumbnails de variação use a UI do Bling: desabilitar cloneInfo, salvar, reabilitar, salvar.",
    }


async def find_and_create(parent_sku: str, variations: List[str], total_stock: int = 0, parent_images: Optional[List[str]] = None) -> dict:
    """Convenience wrapper: fetch parent by SKU, then run full flow."""
    if not parent_sku or not variations:
        return {"ok": False, "reason": "sku ou variações vazios"}
    try:
        resp = await bling_service.bling_request(
            "GET", "/produtos", params={"codigo": parent_sku, "limite": 5}
        )
    except Exception as e:
        return {"ok": False, "reason": f"busca: {e}"}
    if resp.status_code >= 400:
        return {"ok": False, "reason": f"busca HTTP {resp.status_code}"}
    items = (resp.json() or {}).get("data") or []
    target: Optional[dict] = None
    for it in items:
        if (it.get("codigo") or "").strip().upper() == parent_sku.upper():
            target = it
            break
    if not target:
        return {"ok": False, "reason": "produto não encontrado"}
    # Fetch full for variacoes list
    full_resp = await bling_service.bling_request("GET", f"/produtos/{target['id']}")
    full = (full_resp.json() or {}).get("data") if full_resp.status_code < 400 else target
    result = await create_variations(target["id"], full, variations, total_stock, parent_images=parent_images)
    return {"ok": True, **result}
