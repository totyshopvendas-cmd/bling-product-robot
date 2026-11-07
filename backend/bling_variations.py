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
    "amarelo": "AM", "rosa": "RS", "pink": "PK", "roxo": "RX", "laranja": "LR", "cinza": "CZ", "ciano": "CI",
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


async def create_variations(
    parent_id: int,
    parent_current: Optional[dict],
    variations: List[str],
    total_stock: int = 0,
    parent_images: Optional[List[str]] = None,
    explicit_quantities: Optional[dict] = None,
    axis_by_name: Optional[dict] = None,
    preserve_existing: bool = False,
    descriptive_codes: bool = False,
    apply_stock: bool = True,
    clone_info: bool = True,
    copy_images: bool = True,
    retry_mutations: bool = True,
) -> dict:
    """Create variations on a Bling parent. Single PATCH call.

    Returns {created, per_child_stock}.

    If `parent_images` is given (URLs from JohnDrop), each child variation will
    receive a copy of those images via a follow-up PATCH using `imagensURL`.

    If `explicit_quantities` is given (e.g. {"Rosa": 5, "Azul": 3}), each variation
    receives its specified amount. Variations not in the dict receive the equal
    split of remaining stock (Regra de Distribuição Balanceada).
    """
    if not variations:
        return {"created": 0, "per_child_stock": 0}

    # Fetch current parent state (we need name, code, price)
    if not parent_current:
        r = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
        if r.status_code >= 400:
            await add_log("warning", f"Variações pid={parent_id}: produto não encontrado")
            return {"created": 0, "per_child_stock": 0}
        parent_current = (r.json() or {}).get("data") or {}

    if preserve_existing and (parent_current.get("variacoes") or parent_current.get("formato") == "V" or parent_current.get("idProdutoPai")):
        return {"created": 0, "per_child_stock": 0, "preserved": True}

    parent_name = (parent_current.get("nome") or "").strip()
    parent_sku = (parent_current.get("codigo") or "").strip()
    parent_price = parent_current.get("preco") or 0
    if not parent_sku:
        return {"created": 0, "per_child_stock": 0}

    # READ parent's CURRENT stock so we can redistribute when total_stock isn't given.
    # Important: JohnDrop syncs the product to Bling in TWO phases — the product
    # data first (which lets us find it), and the stock saldo a few moments later.
    # If we PATCH formato=V before stock arrives, actionEstoque="Z" zeros it and
    # we permanently lose the count.
    #
    # Solution: poll /estoques/saldos with backoff for up to ~60 seconds. Only
    # proceed once we've captured a real number (or definitively given up).
    already_v = (parent_current.get("formato") or "").upper() == "V" and bool(parent_current.get("variacoes"))
    if already_v:
        total_stock = 0  # estoque já vive nas variações; rebalance cuida da redistribuição
    elif apply_stock and (not total_stock or total_stock <= 0):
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
    skipped = 0
    for raw_name in variations:
        clean = (raw_name or "").strip()
        if not clean:
            continue
        kind = (axis_by_name or {}).get(clean) or _attribute_kind(clean)
        var_label = f"{kind}:{clean}"
        if var_label.lower() in existing_names:
            skipped += 1
            continue
        if descriptive_codes:
            import unicodedata
            normalized = unicodedata.normalize("NFKD", f"{kind}-{clean}").encode("ascii", "ignore").decode()
            sigla = re.sub(r"[^A-Za-z0-9]+", "-", normalized).strip("-").upper()
        else:
            sigla = _variation_sigla(clean)
        used = {v["codigo"] for v in new_vars} | {(v.get("codigo") or "") for v in (parent_current.get("variacoes") or [])}
        child_sku = f"{parent_sku}-{sigla}" if parent_sku else ""
        n = 2
        while child_sku and child_sku in used:
            child_sku = f"{parent_sku}-{sigla}{n}"
            n += 1
        new_vars.append({
            "nome": f"{parent_name} {clean}"[:120],
            "codigo": child_sku,
            "preco": float(parent_price) if parent_price else 0.0,
            "tipo": "P",
            "situacao": "A",  # toggle "Situação do produto" ATIVO
            "formato": "S",
            "variacao": {
                "nome": var_label,
                # toggle "Utilizar informações do produto pai" ATIVO — herda imagens,
                # descrição, categoria, marca, peso, dimensões do pai
                "produtoPai": {"cloneInfo": clone_info},
            },
        })

    if not new_vars:
        if skipped and apply_stock:
            await rebalance_children_stock(parent_id, explicit_quantities or {})
        return {"created": 0, "per_child_stock": 0, "skipped": skipped}

    # Single PATCH — formato change + variations in one shot
    is_already_v = (parent_current.get("formato") or "").upper() == "V"
    payload: dict = {"variacoes": new_vars}
    if not is_already_v:
        payload["formato"] = "V"
        payload["actionEstoque"] = "Z"  # Z = zera estoque antigo do simples

    try:
        resp = await bling_service.bling_request(
            "PATCH", f"/produtos/{parent_id}", json=payload, retry_mutations=retry_mutations,
        )
    except Exception as e:
        await add_log("warning", f"Variações pid={parent_id}: erro de rede — {e}")
        return {"created": 0, "per_child_stock": 0}

    if resp.status_code >= 400:
        await add_log(
            "warning",
            f"Variações pid={parent_id}: Bling rejeitou (HTTP {resp.status_code}) — {resp.text[:500]}",
        )
        return {"created": 0, "per_child_stock": 0}

    created = 0
    saved_ids: List[int] = []
    try:
        body = resp.json()
        vinfo = (body.get("data") or {}).get("variations") or {}
        saved = vinfo.get("saved") or []
        created = len(saved)
        saved_ids = [s["id"] for s in saved if s.get("id")]
    except Exception:
        created = len(new_vars)

    # Build map: saved variation id → its name (Rosa, Azul, P, M etc) from the response
    name_to_id: dict = {}
    try:
        body_data = (resp.json() or {}).get("data") or {}
        for s in (body_data.get("variations") or {}).get("saved") or []:
            sid = s.get("id")
            nome_var = s.get("nomeVariacao") or ""
            # nomeVariacao format: "Cor:Rosa" → take after the colon
            label = nome_var.split(":", 1)[-1].strip() if ":" in nome_var else nome_var.strip()
            if sid and label:
                name_to_id[label] = sid
    except Exception:
        pass

    # Distribute stock — explicit quantities first (including ZEROS for out-of-stock),
    # then equal split for the remaining ones.
    per_child = 0
    stock_errors = []
    if saved_ids and apply_stock:
        explicit_map = explicit_quantities or {}
        remaining_ids = list(saved_ids)
        explicit_total = 0
        for var_name, qty in explicit_map.items():
            sid = name_to_id.get(var_name)
            if not sid:
                stock_errors.append(f"ID não confirmado para {var_name}; estoque não aplicado.")
                continue
            qty_int = max(0, int(qty))
            explicit_total += qty_int
            # Apply absolute (including 0 to ensure out-of-stock variations show 0)
            stock_result = await _set_children_stock([sid], qty_int)
            if not isinstance(stock_result, dict) or stock_result.get("ok") is not True:
                stock_errors.append(f"Saldo {qty_int} não confirmado para {var_name}.")
            if sid in remaining_ids:
                remaining_ids.remove(sid)
        # Equal split between the ones NOT explicitly quantified
        available_stock = max(0, total_stock - explicit_total)
        if remaining_ids:
            per_child = available_stock // len(remaining_ids)
            remainder = available_stock - per_child * len(remaining_ids)
            for i, sid in enumerate(remaining_ids):
                qty = per_child + (1 if i < remainder else 0)
                stock_result = await _set_children_stock([sid], qty)
                if not isinstance(stock_result, dict) or stock_result.get("ok") is not True:
                    stock_errors.append(f"Saldo {qty} não confirmado para filho {sid}.")

        # After distributing, ZERO the parent's stock — Bling tracks parent + children
        # as separate totals. If we don't zero the parent, the dashboard shows DOUBLE.
        if total_stock and total_stock > 0:
            dep_id = await _get_default_deposito_id()
            if dep_id:
                try:
                    zero_result = await bling_service.bling_request(
                        "POST", "/estoques",
                        json={
                            "produto": {"id": parent_id},
                            "deposito": {"id": dep_id},
                            "operacao": "B",
                            "quantidade": 0,
                            "observacoes": "Pai zerado — estoque vive nas variações",
                        },
                    )
                    if zero_result.status_code >= 400:
                        stock_errors.append("Zeragem do saldo do pai não confirmada.")
                except Exception:
                    stock_errors.append("Falha ao zerar saldo do pai.")
            else:
                stock_errors.append("Depósito não localizado para zerar saldo do pai.")

    # Copy parent images onto each child variation so the Bling listing shows
    # a thumbnail for each variation. We RE-FETCH the parent here so we can pull
    # the freshly-hosted Bling URLs (after our PATCH uploaded them) instead of
    # the original JohnDrop S3 presigned URLs (Bling rejects external URLs in
    # variation children with HTTP 500).
    if saved_ids and copy_images and clone_info:
        urls_to_copy = parent_images or []
        try:
            r = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
            if r.status_code < 400:
                refreshed = (r.json() or {}).get("data") or {}
                imgs = (refreshed.get("midia") or {}).get("imagens") or {}
                internal = [(i.get("link") or "") for i in (imgs.get("internas") or []) if i.get("link")]
                if internal:
                    urls_to_copy = internal[:12]
        except Exception:
            pass
        await _copy_images_to_children(saved_ids, urls_to_copy)

    flat = ", ".join(variations[:6]) + ("…" if len(variations) > 6 else "")
    await add_log(
        "warning" if stock_errors else "success",
        f"Variações criadas pid={parent_id}: {created} ({flat}) — "
        + ("estoque pendente de revisão" if stock_errors else f"estoque/variação: {per_child}"),
    )
    if skipped and apply_stock:
        # Já existiam variações: reequilibra (esgotadas → 0, saldo vai para as demais)
        await rebalance_children_stock(parent_id, explicit_quantities or {})
    return {"created": created, "per_child_stock": per_child, "skipped": skipped,
            "stock_ok": (bool(saved_ids) and not stock_errors) if apply_stock else None, "stock_errors": stock_errors}


_ESGOTADO_RE = re.compile(r"esgotad|indispon|sem\s+estoque", re.IGNORECASE)


async def _child_saldo(child_id: int) -> int:
    r = await bling_service.bling_request("GET", "/estoques/saldos", params={"idsProdutos[]": child_id})
    rows = (r.json() or {}).get("data") or [] if r.status_code < 400 else []
    v = (rows[0].get("saldoFisicoTotal") if rows else 0) or 0
    return int(v)


async def rebalance_children_stock(parent_id: int, explicit_quantities: dict) -> dict:
    """Regra TotyShop: variação esgotada fica com 0 e seu saldo é redistribuído
    igualmente entre as variações disponíveis. Idempotente."""
    r = await bling_service.bling_request("GET", f"/produtos/{parent_id}")
    if r.status_code >= 400:
        return {"ok": False}
    parent = (r.json() or {}).get("data") or {}
    children = parent.get("variacoes") or []
    if not children:
        return {"ok": False, "reason": "sem variações"}

    zero_map = {k.strip().lower(): int(v) for k, v in (explicit_quantities or {}).items() if int(v) == 0}
    fixed: dict = {}
    saldos: dict = {}
    for c in children:
        label = ((c.get("variacao") or {}).get("nome") or "").split(":", 1)[-1].strip()
        saldos[c["id"]] = await _child_saldo(c["id"])
        if label.lower() in zero_map or _ESGOTADO_RE.search(label):
            fixed[c["id"]] = 0
        else:
            explicit = (explicit_quantities or {}).get(label)
            if explicit is not None and int(explicit) > 0:
                fixed[c["id"]] = int(explicit)

    total = sum(saldos.values())
    free_ids = [c["id"] for c in children if c["id"] not in fixed]
    pool = total - sum(fixed.values())
    if pool < 0:
        pool = 0
    target: dict = dict(fixed)
    if free_ids:
        per = pool // len(free_ids)
        rem = pool - per * len(free_ids)
        for i, cid in enumerate(free_ids):
            target[cid] = per + (1 if i < rem else 0)
    elif pool and fixed:
        # Todas fixas e sobrou saldo: joga nas fixas > 0 (nunca nas esgotadas)
        avail = [cid for cid, q in fixed.items() if q > 0]
        for cid in avail:
            target[cid] = fixed[cid] + pool // len(avail)

    changed = 0
    for cid, qty in target.items():
        if saldos.get(cid) != qty:
            await _set_children_stock([cid], qty)
            changed += 1
    if changed:
        await add_log(
            "success",
            f"Estoque reequilibrado pid={parent_id}: total {total} → "
            + ", ".join(
                f"{((c.get('variacao') or {}).get('nome') or '').split(':', 1)[-1]}={target.get(c['id'], 0)}"
                for c in children
            ),
        )
    return {"ok": True, "total": total, "changed": changed, "target": {str(k): v for k, v in target.items()}}


_DEPOSITO_CACHE: dict = {"id": None, "checked": False}


# Map of common Portuguese color names → 2-letter abbreviations
_SIGLA_MAP = {
    "azul": "AZ", "amarelo": "AM", "amarela": "AM",
    "branco": "BR", "branca": "BR",
    "preto": "PT", "preta": "PT",
    "verde": "VD",
    "vermelho": "VM", "vermelha": "VM",
    "rosa": "RS", "pink": "PK", "roxo": "RX", "roxa": "RX",
    "laranja": "LJ", "marrom": "MR",
    "cinza": "CZ", "prata": "PR", "dourado": "DR", "dourada": "DR",
    "bege": "BG", "lilas": "LL", "ciano": "CI",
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
    # Nomes compostos ("Rosa Claro", "Azul Escuro"): sigla da cor + inicial dos demais termos
    words = [w for w in re.split(r"[\s\-/]+", clean) if w]
    if len(words) > 1:
        return _variation_sigla(words[0]) + "".join(w[0] for w in words[1:] if w[0].isalnum()).upper()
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


async def _set_children_stock(child_ids: List[int], qty: int) -> dict:
    """Set each child variation's stock to absolute `qty` via POST /estoques.

    Accepts qty=0 to explicitly mark out-of-stock variations (per TotyShop manual:
    variações esgotadas devem ser criadas com saldo zero).

    The PATCH /produtos/{id} endpoint silently ignores stock updates on variations
    (Bling returns 200 but doesn't persist). Must use the dedicated /estoques
    endpoint with operacao="B" (Balanço = define saldo absoluto).
    """
    if not child_ids or qty < 0:
        return {"ok": False, "failed_ids": child_ids}
    dep_id = await _get_default_deposito_id()
    if not dep_id:
        await add_log("warning", "Estoque não distribuído: depósito padrão não encontrado")
        return {"ok": False, "failed_ids": child_ids}
    ok = 0
    failed_ids = []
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
            else:
                failed_ids.append(cid)
        except Exception:
            failed_ids.append(cid)
    if ok:
        await add_log("info", f"Estoque definido: {ok}/{len(child_ids)} variações × {qty} unidades")
    return {"ok": ok == len(child_ids), "failed_ids": failed_ids}


async def _copy_images_to_children(child_ids: List[int], image_urls: List[str]) -> int:
    """Push parent images onto each child variation so the Bling listing shows
    a thumbnail per variation.

    HISTÓRICO: testes anteriores indicaram que Bling com `cloneInfo=true`
    silenciosamente ignora PATCHes em `midia.imagens` de filhos. Porém o
    usuário relata que ANTES funcionava — provavelmente porque a versão
    inicial usava `imagensURL` (URL list) e o Bling baixa o asset no momento
    da chamada. Restauramos essa tentativa: se a Bling aceitar, ótimo
    (variação fica com a mesma imagem do pai); se rejeitar, logamos.

    Estratégia: replica TODAS as imagens do pai em CADA variação
    (não específica por cor). O usuário escolhe depois qual é a "capa"
    correta de cada cor manualmente no painel Bling.
    """
    # Dedupe URLs pelo nome base do arquivo — evita passar a MESMA imagem
    # do JohnDrop em duas fontes (meucatalogofacil.com vs jonhdrop.com.br/uploads)
    seen: set = set()
    dedup_urls: List[str] = []
    for u in image_urls or []:
        if not u or u.startswith(("data:", "blob:")):
            continue
        key = u.split("?")[0].split("#")[0].rsplit("/", 1)[-1]
        if key not in seen:
            seen.add(key)
            dedup_urls.append(u)
    if not dedup_urls or not child_ids:
        return 0
    payload_imgs = [{"link": u} for u in dedup_urls[:12]]
    ok = 0
    failures: List[str] = []
    for cid in child_ids:
        try:
            # STEP 1: limpa imagens antigas do child (Bling acumula em vez de
            # substituir quando se envia `imagensURL`). Sem esse clear, rodar
            # o enrichment duas vezes duplica as imagens.
            await bling_service.bling_request(
                "PATCH", f"/produtos/{cid}",
                json={"midia": {"imagens": {"imagensURL": [], "internas": [], "externas": []}}},
            )
            # STEP 2: aplica as novas
            r = await bling_service.bling_request(
                "PATCH", f"/produtos/{cid}",
                json={"midia": {"imagens": {"imagensURL": payload_imgs}}},
            )
            if r.status_code < 400:
                ok += 1
            else:
                failures.append(f"{cid}:HTTP{r.status_code}")
        except Exception as e:
            failures.append(f"{cid}:{type(e).__name__}")
    if ok:
        await add_log(
            "info",
            f"Imagens replicadas em {ok}/{len(child_ids)} variações "
            f"({len(dedup_urls)} URLs únicas por variação)",
        )
    if failures:
        await add_log(
            "warning",
            f"Replicação de imagens falhou em {len(failures)} variações: "
            f"{', '.join(failures[:5])}",
        )
    return ok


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
