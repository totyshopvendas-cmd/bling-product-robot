"""Playwright bot for Bling 'Gerenciador de arquivos' (anexos.gerenciador.php).

Bling API v3 does not expose file-storage deletion endpoints. Removing duplicate
or orphaned image files in 'Gerenciador de arquivos' both frees paid Bling
storage quota and unlinks those duplicate attachments from products/variations.

Safety guarantees built into every cleanup mode:
  1. Pure decision helpers (``select_rows_for_surgical_delete`` and
     ``select_rows_for_period_delete``) are unit-tested independently of DOM.
  2. Any ``anexo_id`` in ``protected_anexo_ids`` is NEVER selected for deletion.
  3. When matching by filename without an exposed ``anexo_id`` in the DOM, if
     the filename is in ``protected_filenames`` the bot ALWAYS leaves at least
     one copy untouched.
  4. Period cleanup with orphan deletion REQUIRES a complete catalog scan
     (``scan.complete == True``) so active product photos are never mistaken for
     orphans.
  5. Both modes support ``dry_run=True`` to simulate counts without deleting a
     single file.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Set, Tuple

from playwright.async_api import async_playwright

from bling_image_cleaner import get_latest_scan_full
from category_mapping_bot import _bling_login
from db import db
from robot_service import add_log

logger = logging.getLogger(__name__)

BLING_FILES_URL = "https://www.bling.com.br/anexos.gerenciador.php"

_CLEANUP_STATE: dict = {
    "running": False,
    "stop_requested": False,
    "mode": None,
    "dry_run": True,
    "scan_id": None,
    "started_at": None,
    "finished_at": None,
    "phase": "idle",
    "targets_total": 0,
    "processed": 0,
    "deleted": 0,
    "would_delete": 0,
    "protected_skipped": 0,
    "not_found": 0,
    "failed": 0,
    "pages_scanned": 0,
    "error": None,
    "recent_actions": [],
}


def get_cleanup_state() -> dict:
    return dict(_CLEANUP_STATE)


def request_stop_cleanup() -> dict:
    if _CLEANUP_STATE["running"]:
        _CLEANUP_STATE["stop_requested"] = True
    return {"ok": True, "running": _CLEANUP_STATE["running"]}


def _record_action(msg: str) -> None:
    actions = list(_CLEANUP_STATE.get("recent_actions") or [])
    actions.insert(0, f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}")
    _CLEANUP_STATE["recent_actions"] = actions[:40]


async def _persist_cleanup_state() -> None:
    try:
        await db.image_cleaner_state.update_one(
            {"name": "cleanup"},
            {"$set": {**dict(_CLEANUP_STATE), "updated_at": datetime.now(timezone.utc).isoformat()}},
            upsert=True,
        )
    except Exception:
        pass


def select_rows_for_surgical_delete(
    rendered_rows: List[dict],
    filename: str,
    target_duplicate_ids: Set[int],
    target_duplicate_count: int,
    protected_anexo_ids: Set[int],
    protected_filenames: Set[str],
) -> Tuple[List[int], int]:
    """Decide which rendered row indices in Gerenciador de arquivos are SAFE to delete.

    Each item in ``rendered_rows`` has:
      ``{"row_index": int, "filename": str, "anexo_id": Optional[int]}``

    Returns ``(row_indices_to_delete, protected_skipped_count)``.
    """
    target_fn = (filename or "").strip().casefold()
    exact_rows = [
        r for r in rendered_rows
        if (r.get("filename") or "").strip().casefold() == target_fn
    ]
    if not exact_rows:
        return [], 0

    rows_with_id = [r for r in exact_rows if r.get("anexo_id") is not None]
    to_delete: List[int] = []
    skipped_protected = 0

    if rows_with_id and target_duplicate_ids:
        for r in exact_rows:
            aid = r.get("anexo_id")
            if aid is not None and int(aid) in protected_anexo_ids:
                skipped_protected += 1
                continue
            if aid is not None and int(aid) in target_duplicate_ids:
                to_delete.append(int(r["row_index"]))
        return to_delete, skipped_protected

    # Fallback when DOM does not expose anexo_id on rows:
    # NEVER delete the last copy of a filename that is in protected_filenames!
    is_protected_name = (filename or "").strip() in protected_filenames or any(
        fn.casefold() == target_fn for fn in protected_filenames
    )
    if is_protected_name:
        max_safe = max(0, len(exact_rows) - 1)
        limit = min(max(0, int(target_duplicate_count)), max_safe)
        skipped_protected = 1 if exact_rows else 0
        # Keep the last row (typically oldest in descending date order) and
        # delete the newer duplicate copies first.
        to_delete = [int(r["row_index"]) for r in exact_rows[:limit]]
        return to_delete, skipped_protected

    # Filename is NOT protected anywhere (e.g. unique random hex filename
    # belonging exclusively to a duplicate copy).
    limit = min(max(0, int(target_duplicate_count)), len(exact_rows))
    to_delete = [int(r["row_index"]) for r in exact_rows[:limit]]
    return to_delete, 0


def select_rows_for_period_delete(
    rendered_rows: List[dict],
    protected_anexo_ids: Set[int],
    protected_filenames: Set[str],
    duplicate_anexo_ids: Set[int],
    seen_protected_filenames: Optional[Set[str]] = None,
) -> Tuple[List[int], int]:
    """Decide which rows on a period-filtered page are safe to delete.

    Rules:
      - If row has ``anexo_id`` in ``protected_anexo_ids`` → ALWAYS SKIP (protected).
      - If row has ``anexo_id`` in ``duplicate_anexo_ids`` → SAFE TO DELETE.
      - If row's filename is in ``protected_filenames`` → ALWAYS SKIP (protected)
        unless its exact ``anexo_id`` was positively confirmed as a duplicate.
      - Otherwise (not protected by ID or filename in a COMPLETE catalog scan)
        → ORPHAN / UNREFERENCED → SAFE TO DELETE.
    """
    protected_fn_lower = {fn.strip().casefold() for fn in protected_filenames if fn}
    to_delete: List[int] = []
    skipped_protected = 0

    for r in rendered_rows:
        aid = r.get("anexo_id")
        fn = (r.get("filename") or "").strip()
        fn_low = fn.casefold()

        if aid is not None:
            aid_int = int(aid)
            if aid_int in protected_anexo_ids:
                skipped_protected += 1
                continue
            if aid_int in duplicate_anexo_ids:
                to_delete.append(int(r["row_index"]))
                continue

        if fn_low and fn_low in protected_fn_lower:
            skipped_protected += 1
            if seen_protected_filenames is not None:
                seen_protected_filenames.add(fn_low)
            continue

        # Neither protected by ID nor by active filename → unreferenced orphan
        if fn:
            to_delete.append(int(r["row_index"]))

    return to_delete, skipped_protected


async def _extract_rendered_rows(page) -> List[dict]:
    """Inspect current table rows in Bling's anexos.gerenciador.php."""
    return await page.evaluate(
        """() => {
            const trs = Array.from(document.querySelectorAll('table tbody tr'));
            const out = [];
            trs.forEach((tr, idx) => {
                const link = tr.querySelector('a');
                const cb = tr.querySelector('input[type="checkbox"]');
                const delBtn = tr.querySelector('span[title*="Excluir"], [onclick*="excluir"], [onclick*="Excluir"]');
                const filename = (link ? link.textContent : '').trim();
                if (!filename) return;
                const candidates = [
                    tr.getAttribute('id'),
                    tr.getAttribute('data-id'),
                    cb ? cb.getAttribute('value') : '',
                    cb ? cb.getAttribute('id') : '',
                    cb ? cb.getAttribute('data-id') : '',
                    link ? link.getAttribute('href') : '',
                    link ? link.getAttribute('onclick') : '',
                    delBtn ? delBtn.getAttribute('onclick') : '',
                ].filter(Boolean).join(' ');
                const m = candidates.match(/(?:^|[^0-9])([0-9]{6,15})(?:$|[^0-9])/);
                const anexoId = m ? parseInt(m[1], 10) : null;
                const tds = Array.from(tr.querySelectorAll('td')).map(td => td.textContent.trim());
                out.push({
                    row_index: idx,
                    filename,
                    anexo_id: Number.isFinite(anexoId) ? anexoId : null,
                    cells: tds.slice(0, 6),
                });
            });
            return out;
        }"""
    )


async def _delete_selected_rows_on_page(page, row_indices: List[int]) -> int:
    """Check only the specified row checkboxes, click bulk delete, and confirm."""
    if not row_indices:
        return 0
    # Uncheck header select-all and any checked rows first
    await page.evaluate(
        """() => {
            document.querySelectorAll('input[type="checkbox"]').forEach(cb => {
                if (cb.checked) cb.click();
            });
        }"""
    )
    await page.wait_for_timeout(200)

    checked = await page.evaluate(
        """(indices) => {
            const set = new Set(indices);
            const trs = Array.from(document.querySelectorAll('table tbody tr'));
            let count = 0;
            trs.forEach((tr, idx) => {
                if (!set.has(idx)) return;
                const cb = tr.querySelector('input[type="checkbox"]');
                if (cb && !cb.checked) {
                    cb.click();
                    count++;
                }
            });
            return count;
        }""",
        row_indices,
    )
    if not checked:
        return 0

    await page.wait_for_timeout(400)

    # Click the bulk-delete trash button in the top toolbar (right of search bar)
    clicked_trash = await page.evaluate(
        """() => {
            const selectors = [
                'button[title*="Excluir"]',
                'a[title*="Excluir"]',
                '[data-original-title*="Excluir"]',
                '.btn-excluir',
                'button:has(.fa-trash)',
                'button:has(.fa-trash-alt)',
                'button:has(.fas.fa-trash-alt)',
                'button:has(svg)',
            ];
            for (const sel of selectors) {
                const els = Array.from(document.querySelectorAll(sel));
                for (const el of els) {
                    if (el.closest('table tbody')) continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0) {
                        el.click();
                        return true;
                    }
                }
            }
            // Fallback: icon inside toolbar outside table
            const icons = Array.from(document.querySelectorAll('i.fa-trash, i.fa-trash-alt, span.fa-trash, span[class*="trash"]'));
            for (const ic of icons) {
                if (ic.closest('table tbody')) continue;
                const target = ic.closest('button, a, div') || ic;
                target.click();
                return true;
            }
            return false;
        }"""
    )
    if not clicked_trash:
        raise RuntimeError("Botão de lixeira em lote não encontrado no Gerenciador de arquivos")

    await page.wait_for_timeout(700)

    # Confirm modal: Bling shows 'Excluir Arquivos' (or 'Sim'/'Confirmar')
    confirm_selectors = [
        'button:has-text("Excluir Arquivos")',
        'button:has-text("Excluir arquivos")',
        'button:has-text("Excluir")',
        'button:has-text("Confirmar")',
        'button:has-text("Sim")',
    ]
    confirmed = False
    for sel in confirm_selectors:
        btn = await page.query_selector(sel)
        if btn and await btn.is_visible():
            await btn.click()
            confirmed = True
            break
    if not confirmed:
        raise RuntimeError("Botão de confirmação 'Excluir Arquivos' não encontrado")

    await page.wait_for_timeout(1800)
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    return int(checked)


async def _apply_search_filename(page, filename: str) -> None:
    inp = await page.query_selector(
        'input[placeholder*="Pesquisa por nome"], input[placeholder*="nome de arquivo"], input[type="search"]'
    )
    if not inp:
        raise RuntimeError("Campo 'Pesquisa por nome de arquivo' não encontrado")
    await inp.click()
    await inp.fill("")
    await inp.fill(filename)
    await inp.press("Enter")
    await page.wait_for_timeout(1400)
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass


async def _apply_period_filter(page, start_date: str, end_date: str) -> None:
    """Open date filter popover, pick 'Período customizado', fill dates, and click Filtrar."""
    # Click calendar icon button next to search bar
    cal_opened = await page.evaluate(
        """() => {
            const btns = Array.from(document.querySelectorAll('button, span, a, div'));
            for (const b of btns) {
                if (b.closest('table')) continue;
                const cls = (b.className || '').toString();
                const title = (b.getAttribute('title') || '').toLowerCase();
                if (cls.includes('calendar') || title.includes('período') || title.includes('data')) {
                    const target = b.closest('button, a') || b;
                    const rect = target.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0 && rect.top < 300) {
                        target.click();
                        return true;
                    }
                }
            }
            return false;
        }"""
    )
    if not cal_opened:
        raise RuntimeError("Botão de filtro por período (calendário) não encontrado")

    await page.wait_for_timeout(600)
    custom_btn = await page.query_selector('text=Período customizado')
    if custom_btn:
        await custom_btn.click()
        await page.wait_for_timeout(500)

    # Fill start & end date inputs (DD/MM/YYYY)
    filled = await page.evaluate(
        """([startVal, endVal]) => {
            const inputs = Array.from(document.querySelectorAll('input')).filter(i => {
                const rect = i.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) return false;
                const v = (i.value || '').trim();
                const ph = (i.placeholder || '').toLowerCase();
                return /^\\d{2}\\/\\d{2}\\/\\d{4}$/.test(v) || ph.includes('data') || ph.includes('início') || ph.includes('fim');
            });
            if (inputs.length < 2) return false;
            const setVal = (el, val) => {
                el.focus();
                el.value = val;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.blur();
            };
            setVal(inputs[0], startVal);
            setVal(inputs[1], endVal);
            return true;
        }""",
        [start_date, end_date],
    )
    if not filled:
        raise RuntimeError("Campos de 'Início do período' e 'Fim do período' não encontrados")

    await page.wait_for_timeout(400)
    filtrar = await page.query_selector('button:has-text("Filtrar")')
    if not filtrar:
        raise RuntimeError("Botão 'Filtrar' não encontrado no popover de período")
    await filtrar.click()
    await page.wait_for_timeout(2000)
    try:
        await page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass


async def _goto_next_page(page) -> bool:
    """Click next pagination button if available and enabled."""
    return bool(await page.evaluate(
        """() => {
            const candidates = Array.from(document.querySelectorAll(
                '.pagination a, .pagination button, [class*="pagin"] a, [class*="pagin"] button, a[rel="next"]'
            ));
            for (const el of candidates) {
                const txt = (el.textContent || '').trim().toLowerCase();
                const title = (el.getAttribute('title') || '').toLowerCase();
                const aria = (el.getAttribute('aria-label') || '').toLowerCase();
                const disabled = el.disabled || el.classList.contains('disabled') || el.closest('.disabled');
                if (disabled) continue;
                if (txt === '>' || txt === '»' || txt.includes('próxim') || title.includes('próxim') || aria.includes('next')) {
                    el.click();
                    return true;
                }
            }
            return false;
        }"""
    ))


def _validate_br_date(val: str) -> str:
    s = (val or "").strip()
    if not re.match(r"^\d{2}/\d{2}/\d{4}$", s):
        raise ValueError(f"Data inválida '{val}' — use o formato DD/MM/AAAA (ex: 01/06/2025)")
    return s


async def test_bling_web_login(bling_user: str, bling_pass: str) -> dict:
    """Verify Bling web credentials and read current file count in Gerenciador de arquivos (read-only)."""
    if not (bling_user or "").strip() or not (bling_pass or "").strip():
        return {"ok": False, "error": "Informe usuário e senha web do Bling."}
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                ctx = await browser.new_context()
                page = await ctx.new_page()
                await _bling_login(page, bling_user.strip(), bling_pass)
                await page.goto(BLING_FILES_URL, wait_until="networkidle", timeout=60000)
                await page.wait_for_timeout(1500)
                if "login" in page.url.lower():
                    return {"ok": False, "error": "Bling redirecionou para login (credenciais inválidas ou 2FA)."}
                info = await page.evaluate(
                    """() => {
                        const txt = document.body ? document.body.innerText : '';
                        const m = txt.match(/Quantidade de arquivos\\s*([0-9\\.]+)/i);
                        const count = m ? parseInt(m[1].replace(/\\./g, ''), 10) : null;
                        const rows = document.querySelectorAll('table tbody tr').length;
                        return { count: Number.isFinite(count) ? count : null, rows };
                    }"""
                )
                files_count = info.get("count")
                rows_count = info.get("rows") or 0
                msg = (
                    f"Login web Bling OK! {files_count:,} arquivos encontrados no Gerenciador de arquivos.".replace(",", ".")
                    if files_count is not None
                    else f"Login web Bling OK! Gerenciador de arquivos aberto ({rows_count} itens na primeira página)."
                )
                return {
                    "ok": True,
                    "files_count": files_count,
                    "rows_visible": rows_count,
                    "message": msg,
                }
            finally:
                try:
                    await browser.close()
                except Exception:
                    pass
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:250]}


async def run_surgical_cleanup(
    bling_user: str,
    bling_pass: str,
    scan_id: Optional[str] = None,
    product_ids: Optional[List[int]] = None,
    dry_run: bool = True,
    max_deletes: int = 500,
) -> dict:
    """Delete ONLY confirmed duplicate/triplicate images in Bling Gerenciador de arquivos."""
    if _CLEANUP_STATE["running"]:
        return {"ok": False, "reason": "Limpeza já em execução"}

    scan = await get_latest_scan_full(scan_id)
    if not scan:
        return {"ok": False, "reason": "Execute primeiro a Análise de Duplicatas (Etapa 1)."}

    all_dups = scan.get("duplicates") or []
    if product_ids:
        allowed = {int(pid) for pid in product_ids}
        all_dups = [
            d for d in all_dups
            if int(d.get("parent_id") or d.get("product_id") or 0) in allowed
            or int(d.get("product_id") or 0) in allowed
        ]
    if not all_dups:
        return {"ok": False, "reason": "Nenhuma imagem duplicada selecionada para remoção."}

    protected_anexo_ids = {int(x) for x in (scan.get("protected_anexo_ids") or [])}
    protected_filenames = set(scan.get("protected_filenames") or [])

    # Group targets by filename so each search handles all duplicates of that filename
    by_filename: Dict[str, List[dict]] = defaultdict(list)
    for d in all_dups:
        fn = (d.get("filename") or "").strip()
        if fn:
            by_filename[fn].append(d)

    _CLEANUP_STATE.update({
        "running": True,
        "stop_requested": False,
        "mode": "surgical",
        "dry_run": bool(dry_run),
        "scan_id": scan.get("scan_id"),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "phase": "login",
        "targets_total": len(all_dups),
        "processed": 0,
        "deleted": 0,
        "would_delete": 0,
        "protected_skipped": 0,
        "not_found": 0,
        "failed": 0,
        "pages_scanned": 0,
        "error": None,
        "recent_actions": [],
    })
    await _persist_cleanup_state()
    await add_log(
        "info",
        f"LimpezaImagens (Cirúrgica, dry_run={dry_run}): iniciando para {len(all_dups)} "
        f"duplicatas ({len(by_filename)} nomes únicos).",
    )

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                ctx = await browser.new_context()
                page = await ctx.new_page()
                _record_action("Fazendo login no Bling...")
                await _bling_login(page, bling_user, bling_pass)
                _record_action("Login no Bling concluído; abrindo Gerenciador de arquivos...")

                _CLEANUP_STATE["phase"] = "cleaning"
                await _persist_cleanup_state()
                await page.goto(BLING_FILES_URL, wait_until="networkidle", timeout=60000)
                await page.wait_for_timeout(1500)

                total_acted = 0
                for filename, items in by_filename.items():
                    if _CLEANUP_STATE["stop_requested"]:
                        _record_action("Interrompido pelo usuário.")
                        break
                    if max_deletes > 0 and total_acted >= max_deletes:
                        _record_action(f"Limite de segurança ({max_deletes} arquivos) atingido.")
                        break

                    try:
                        await _apply_search_filename(page, filename)
                        rows = await _extract_rendered_rows(page)
                        if not rows:
                            _CLEANUP_STATE["not_found"] += len(items)
                            _CLEANUP_STATE["processed"] += len(items)
                            _record_action(f"Não encontrado (já removido?): {filename}")
                            continue

                        target_ids = {int(i["anexo_id"]) for i in items if i.get("anexo_id") is not None}
                        indices, skipped_prot = select_rows_for_surgical_delete(
                            rendered_rows=rows,
                            filename=filename,
                            target_duplicate_ids=target_ids,
                            target_duplicate_count=len(items),
                            protected_anexo_ids=protected_anexo_ids,
                            protected_filenames=protected_filenames,
                        )
                        _CLEANUP_STATE["protected_skipped"] += skipped_prot
                        if max_deletes > 0 and total_acted + len(indices) > max_deletes:
                            indices = indices[: max(0, max_deletes - total_acted)]

                        if not indices:
                            _record_action(f"Protegido (mantida cópia única): {filename}")
                        elif dry_run:
                            _CLEANUP_STATE["would_delete"] += len(indices)
                            total_acted += len(indices)
                            _record_action(f"[SIMULAÇÃO] Apagaria {len(indices)} cópia(s) de {filename}")
                        else:
                            removed = await _delete_selected_rows_on_page(page, indices)
                            _CLEANUP_STATE["deleted"] += removed
                            total_acted += removed
                            _record_action(f"Apagado(s) {removed} arquivo(s) duplicado(s): {filename}")

                        _CLEANUP_STATE["processed"] += len(items)
                        await _persist_cleanup_state()
                    except Exception as exc:
                        _CLEANUP_STATE["failed"] += len(items)
                        _CLEANUP_STATE["processed"] += len(items)
                        _record_action(f"Erro em {filename}: {str(exc)[:100]}")
                        logger.warning("Limpeza cirúrgica falhou em %s: %s", filename, exc)
            finally:
                try:
                    await browser.close()
                except Exception:
                    pass

        _CLEANUP_STATE.update({
            "running": False,
            "phase": "stopped" if _CLEANUP_STATE["stop_requested"] else "done",
            "finished_at": datetime.now(timezone.utc).isoformat(),
        })
        await _persist_cleanup_state()
        await add_log(
            "success",
            f"LimpezaImagens (Cirúrgica) finalizada: "
            f"{'simulados=' + str(_CLEANUP_STATE['would_delete']) if dry_run else 'apagados=' + str(_CLEANUP_STATE['deleted'])}, "
            f"protegidos={_CLEANUP_STATE['protected_skipped']}, falhas={_CLEANUP_STATE['failed']}.",
        )
        return {"ok": True, "state": get_cleanup_state()}
    except Exception as exc:
        logger.exception("Limpeza cirúrgica erro fatal: %s", exc)
        _CLEANUP_STATE.update({
            "running": False,
            "phase": "error",
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": str(exc)[:300],
        })
        await _persist_cleanup_state()
        await add_log("error", f"LimpezaImagens (Cirúrgica): erro — {str(exc)[:200]}")
        return {"ok": False, "error": str(exc)[:300]}


async def run_period_cleanup(
    bling_user: str,
    bling_pass: str,
    start_date: str,
    end_date: str,
    scan_id: Optional[str] = None,
    dry_run: bool = True,
    max_pages: int = 20,
    max_deletes: int = 1000,
) -> dict:
    """Clean duplicate/orphaned files in a custom date range of Gerenciador de arquivos.

    SAFETY GATE:
      Requires a COMPLETE catalog scan (``scan.complete == True`` and
      ``scan.scope == 'all'``) so that every active product photo in Bling is
      protected in the whitelist before deleting unreferenced files.
    """
    if _CLEANUP_STATE["running"]:
        return {"ok": False, "reason": "Limpeza já em execução"}

    start_clean = _validate_br_date(start_date)
    end_clean = _validate_br_date(end_date)

    scan = await get_latest_scan_full(scan_id)
    if not scan or not scan.get("complete") or scan.get("scope") != "all":
        return {
            "ok": False,
            "reason": (
                "Escudo Anti-Perda: para limpeza por período, execute primeiro uma "
                "Análise com escopo 'Catálogo Completo' (sem limite) para mapear 100% "
                "das fotos em uso nos produtos ativos."
            ),
        }

    protected_anexo_ids = {int(x) for x in (scan.get("protected_anexo_ids") or [])}
    protected_filenames = set(scan.get("protected_filenames") or [])
    duplicate_anexo_ids = {
        int(d["anexo_id"]) for d in (scan.get("duplicates") or [])
        if d.get("anexo_id") is not None
    }

    _CLEANUP_STATE.update({
        "running": True,
        "stop_requested": False,
        "mode": "period",
        "dry_run": bool(dry_run),
        "scan_id": scan.get("scan_id"),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "phase": "login",
        "targets_total": 0,
        "processed": 0,
        "deleted": 0,
        "would_delete": 0,
        "protected_skipped": 0,
        "not_found": 0,
        "failed": 0,
        "pages_scanned": 0,
        "error": None,
        "recent_actions": [],
    })
    await _persist_cleanup_state()
    await add_log(
        "info",
        f"LimpezaImagens (Período {start_clean}–{end_clean}, dry_run={dry_run}): "
        f"escudo ativo com {len(protected_anexo_ids)} IDs e {len(protected_filenames)} nomes protegidos.",
    )

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                ctx = await browser.new_context()
                page = await ctx.new_page()
                _record_action("Fazendo login no Bling...")
                await _bling_login(page, bling_user, bling_pass)

                _CLEANUP_STATE["phase"] = "filtering"
                await _persist_cleanup_state()
                await page.goto(BLING_FILES_URL, wait_until="networkidle", timeout=60000)
                await page.wait_for_timeout(1500)

                _record_action(f"Aplicando período customizado: {start_clean} até {end_clean}...")
                await _apply_period_filter(page, start_clean, end_clean)

                _CLEANUP_STATE["phase"] = "cleaning"
                await _persist_cleanup_state()

                total_acted = 0
                for page_num in range(1, max(1, int(max_pages)) + 1):
                    if _CLEANUP_STATE["stop_requested"]:
                        _record_action("Interrompido pelo usuário.")
                        break
                    if max_deletes > 0 and total_acted >= max_deletes:
                        _record_action(f"Limite de segurança ({max_deletes} arquivos) atingido.")
                        break

                    rows = await _extract_rendered_rows(page)
                    if not rows:
                        _record_action("Nenhum arquivo restante nesta página.")
                        break

                    _CLEANUP_STATE["pages_scanned"] = page_num
                    _CLEANUP_STATE["processed"] += len(rows)

                    indices, skipped_prot = select_rows_for_period_delete(
                        rendered_rows=rows,
                        protected_anexo_ids=protected_anexo_ids,
                        protected_filenames=protected_filenames,
                        duplicate_anexo_ids=duplicate_anexo_ids,
                    )
                    _CLEANUP_STATE["protected_skipped"] += skipped_prot
                    if max_deletes > 0 and total_acted + len(indices) > max_deletes:
                        indices = indices[: max(0, max_deletes - total_acted)]

                    if not indices:
                        _record_action(
                            f"Página {page_num}: todos os {len(rows)} arquivos estão em uso (protegidos)."
                        )
                    elif dry_run:
                        _CLEANUP_STATE["would_delete"] += len(indices)
                        total_acted += len(indices)
                        _record_action(
                            f"[SIMULAÇÃO] Página {page_num}: apagaria {len(indices)}/{len(rows)} "
                            f"(protegidos: {skipped_prot})."
                        )
                    else:
                        removed = await _delete_selected_rows_on_page(page, indices)
                        _CLEANUP_STATE["deleted"] += removed
                        total_acted += removed
                        _record_action(
                            f"Página {page_num}: apagados {removed}/{len(rows)} arquivos "
                            f"(protegidos: {skipped_prot})."
                        )

                    await _persist_cleanup_state()

                    # Advance page only in dry_run or when all remaining rows on
                    # this page are protected (otherwise deleting rows already
                    # shifted the next items into the current page!).
                    if dry_run or not indices:
                        moved = await _goto_next_page(page)
                        if not moved:
                            break
                        await page.wait_for_timeout(1500)
            finally:
                try:
                    await browser.close()
                except Exception:
                    pass

        _CLEANUP_STATE.update({
            "running": False,
            "phase": "stopped" if _CLEANUP_STATE["stop_requested"] else "done",
            "finished_at": datetime.now(timezone.utc).isoformat(),
        })
        await _persist_cleanup_state()
        await add_log(
            "success",
            f"LimpezaImagens (Período {start_clean}–{end_clean}) finalizada: "
            f"{'simulados=' + str(_CLEANUP_STATE['would_delete']) if dry_run else 'apagados=' + str(_CLEANUP_STATE['deleted'])}, "
            f"protegidos={_CLEANUP_STATE['protected_skipped']}.",
        )
        return {"ok": True, "state": get_cleanup_state()}
    except Exception as exc:
        logger.exception("Limpeza por período erro fatal: %s", exc)
        _CLEANUP_STATE.update({
            "running": False,
            "phase": "error",
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": str(exc)[:300],
        })
        await _persist_cleanup_state()
        await add_log("error", f"LimpezaImagens (Período): erro — {str(exc)[:200]}")
        return {"ok": False, "error": str(exc)[:300]}
