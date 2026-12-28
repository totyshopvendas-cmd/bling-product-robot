"""One decision contract for supplier robots; never invent child combinations."""
from datetime import datetime, timezone
import re
import unicodedata

import bling_service
from db import db
from robot_service import add_log
from variation_detector import analyze_variations
from product_shape import is_variation_child


def build_variation_plan(description: str, title: str = "", current: dict = None,
                         allow_create: bool = True) -> dict:
    analysis = analyze_variations(description, title).model_dump()
    axes = [axis for axis in analysis["axes"] if axis["should_create"]]
    entries = [dict(axis=axis["axis"], **option) for axis in axes for option in axis["options"]]
    status, reason = "no_variations", analysis["summary"]
    if axes:
        status, reason = "ready", analysis["summary"]
    if not (description or "").strip():
        status, reason = "review", "Descrição original ausente: não é possível concluir se existem variações."
    if len(axes) > 1:
        status = "review"
        reason = "Mais de um eixo: revisar combinações do fornecedor antes de criar filhos."
    elif len(entries) > 20:
        status, reason = "review", "Mais de 20 opções: revisão necessária antes de criar variações."
    if (current or {}).get("variacoes") or (current or {}).get("formato") == "V" or is_variation_child(current):
        status, reason = "preserved", "Produto com variações ou produto filho: cadastro e estoques preservados."
        if not is_variation_child(current):
            def normalized(value):
                value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
                return re.sub(r"\s+", "", value)
            existing = [(child.get("variacao") or {}).get("nome") for child in (current or {}).get("variacoes", [])]
            expected = {normalized(f"{entry['axis']}:{entry['value']}") for entry in entries}
            if not (description or "").strip() or (existing and all(existing) and {normalized(x) for x in existing} != expected):
                status = "review"
                reason = "Variações existentes precisam de conferência com a descrição original; nenhuma foi excluída ou alterada."
    elif status == "ready" and not allow_create:
        status, reason = "preview", "Somente análise neste fluxo; nenhuma variação será alterada."
    return {"status": status, "reason": reason, "analysis": analysis, "entries": entries,
            "created": 0, "applied": False}


async def apply_variation_plan(product_id: int, full: dict, description: str, title: str,
                               sku: str, images=None, total_stock: int = 0,
                               allow_create: bool = False, source: str = "johndrop") -> dict:
    plan = build_variation_plan(description, title, full, allow_create)
    try:
        if plan["status"] == "ready":
            # A failed read must NEVER be replaced by stale product state before a write.
            response = await bling_service.bling_request("GET", f"/produtos/{product_id}")
            if response.status_code >= 400:
                raise RuntimeError(f"Não foi possível conferir o produto (HTTP {response.status_code}).")
            latest = (response.json() or {}).get("data") or {}
            if not latest.get("id") or not latest.get("codigo"):
                raise RuntimeError("Bling não retornou o produto completo; variações não aplicadas.")
            plan = build_variation_plan(description, title, latest, allow_create)
            if plan["status"] == "ready":
                import bling_variations
                entries = plan["entries"]
                result = await bling_variations.create_variations(
                    product_id, latest, [entry["value"] for entry in entries],
                    total_stock=total_stock, parent_images=images,
                    explicit_quantities={e["value"]: e["stock"] for e in entries if e["stock"] is not None},
                    axis_by_name={e["value"]: e["axis"] for e in entries},
                    preserve_existing=True, descriptive_codes=True,
                )
                plan["created"] = result.get("created", 0)
                plan["applied"] = plan["created"] > 0
                plan["stock_confirmed"] = result.get("stock_ok") is True
                plan["stock_errors"] = result.get("stock_errors") or []
                plan["status"] = "applied" if plan["created"] == len(entries) and plan["stock_confirmed"] else "review"
                plan["reason"] = (f"{plan['created']} variações criadas com saldos confirmados." if plan["status"] == "applied"
                                  else f"{plan['created']} filhos criados; criação ou estoque não concluído. Revisão necessária, sem nova tentativa automática.")
    except Exception as exc:
        plan.update(status="error", reason=f"Variações não concluídas: {str(exc)[:160]}")
    await add_log("warning" if plan["status"] in {"review", "error"} else "info",
                  f"Variações {source} / {sku}: {plan['reason']}")
    # Persist only our serializable decision, never a Bling/Mongo document.
    await db.robot_variation_decisions.update_one(
        {"source": source, "sku": sku},
        {"$set": {"product_id": product_id, "plan": plan,
                  "updated_at": datetime.now(timezone.utc).isoformat()}}, upsert=True,
    )
    return plan