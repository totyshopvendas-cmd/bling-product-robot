import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { AlertTriangle, CheckCircle2, RefreshCw, Search, ShieldCheck, Wand2 } from "lucide-react";
import { endpoints } from "@/lib/api";
import { logger } from "@/lib/logger";

const POLL_MS = 3000;

function errText(err) {
  const detail = err?.response?.data?.detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg || JSON.stringify(d)).join("; ");
  if (typeof detail === "object" && detail) return JSON.stringify(detail);
  return detail || err?.message || "Falha na auditoria";
}

export default function BlingAudit() {
  const [status, setStatus] = useState(null);
  const [issues, setIssues] = useState([]);
  const [bling, setBling] = useState(null);
  const [kind, setKind] = useState("all");
  const [maxProducts, setMaxProducts] = useState(1000);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState("");

  const load = useCallback(async () => {
    const [statusRes, issuesRes, blingRes] = await Promise.allSettled([
      endpoints.blingAuditStatus(),
      endpoints.blingAuditIssues(kind, 100),
      endpoints.blingStatus(),
    ]);
    if (blingRes.status === "fulfilled") setBling(blingRes.value.data);
    else setBling(null);
    if (statusRes.status === "fulfilled") setStatus(statusRes.value.data);
    else logger.error("bling audit status", statusRes.reason);
    if (issuesRes.status === "fulfilled") setIssues(issuesRes.value.data || []);
    else logger.error("bling audit issues", issuesRes.reason);
    const failed = [statusRes, issuesRes].find((r) => r.status === "rejected");
    setLoadError(failed ? errText(failed.reason) : "");
  }, [kind]);

  useEffect(() => {
    load();
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const run = async (fn, message) => {
    setBusy(true);
    try {
      await fn();
      toast.success(message);
      await load();
    } catch (err) {
      toast.error(errText(err));
    } finally {
      setBusy(false);
    }
  };

  const running = status?.state === "running";
  const safeMax = (() => {
    const n = Number(maxProducts);
    if (!Number.isFinite(n)) return 1000;
    return Math.max(1, Math.min(Math.trunc(n), 50000));
  })();
  const canApplySafe = Boolean(bling?.connected && !bling?.needs_reconnect && (status?.counts?.safe_pending || 0) > 0);
  const canRunPreview = Boolean(bling?.connected && !bling?.needs_reconnect);
  const reconnectMessage = (() => {
    if (bling?.needs_reconnect || bling?.connected === false) {
      return "Bling precisa ser reconectado em Configurações antes de varrer catálogo ou aplicar correções.";
    }
    const msg = `${status?.message || ""} ${loadError || ""}`.toLowerCase();
    if (msg.includes("invalid_token") || msg.includes("401") || msg.includes("token bling") || msg.includes("reconecte")) {
      return "Token Bling expirou — reconecte em Configurações antes de rodar a auditoria.";
    }
    return "";
  })();

  return (
    <div className="space-y-6" data-testid="bling-audit-page">
      <div>
        <div className="label-overline mb-1">Bling seguro</div>
        <h1 className="font-display text-3xl font-bold tracking-tighter">Auditoria Bling</h1>
        <p className="text-sm text-muted-foreground mt-1 max-w-3xl">
          Varre o catálogo, mostra produtos que precisam marca/IA/campos de marketplace e separa possíveis exclusões para revisão. Nada é excluído automaticamente.
        </p>
      </div>

      <section className="grid grid-cols-2 md:grid-cols-5 border border-border bg-white divide-x divide-y md:divide-y-0 divide-border" data-testid="bling-audit-metrics">
        <Metric label="Varridos" value={status?.scanned || 0} testid="audit-scanned-count" />
        <Metric label="Marcas" value={status?.counts?.brand_pending || 0} testid="audit-brand-count" tone="emerald" />
        <Metric label="IA/Campos" value={status?.counts?.needs_ai || 0} testid="audit-ai-count" tone="amber" />
        <Metric label="Revisar exclusão" value={status?.counts?.delete_review || 0} testid="audit-delete-count" tone="rose" />
        <Metric label="Aplicados" value={status?.safe_applied || 0} testid="audit-applied-count" />
      </section>

      <section className="border border-border bg-white p-5 space-y-4" data-testid="bling-audit-controls">
        <div className="grid gap-4 md:grid-cols-[1fr_220px]">
          <div className="bg-zinc-50 border border-border p-4">
            <div className="label-overline mb-1">Acontecendo agora</div>
            <div className="font-mono text-sm break-words" data-testid="audit-current-action">
              {status?.current || status?.message || (running ? "Rodando..." : "Aguardando comando")}
            </div>
          </div>
          <label className="block">
            <span className="label-overline">Limite se prévia parcial</span>
            <input
              data-testid="audit-max-products-input"
              type="number"
              min="1"
              max="50000"
              value={maxProducts}
              onChange={(e) => setMaxProducts(e.target.value)}
              className="mt-2 w-full border border-border px-3 py-2 text-sm outline-none focus:border-[#EE7B22]"
            />
          </label>
        </div>

        <div className="flex flex-wrap gap-2">
          <ActionButton testid="audit-preview-button" disabled={busy || running || !canRunPreview} icon={Search} onClick={() => run(() => endpoints.blingAuditPreviewStart(safeMax), "Prévia de auditoria iniciada")}>
            Gerar prévia catálogo
          </ActionButton>
          <ActionButton testid="audit-safe-apply-button" disabled={busy || running || !canApplySafe} primary icon={Wand2} onClick={() => run(() => endpoints.blingAuditSafeCorrectionsStart(50), "Correções seguras iniciadas")}>
            Aplicar marcas seguras
          </ActionButton>
          <ActionButton testid="audit-refresh-button" disabled={busy} icon={RefreshCw} onClick={load}>Atualizar</ActionButton>
        </div>

        <p className="text-xs text-muted-foreground" data-testid="audit-full-catalog-note">
          O botão acima faz catálogo inteiro quando o Bling está conectado. O limite é usado somente em auditorias parciais internas.
        </p>

        <div className="border border-amber-200 bg-amber-50 text-amber-900 p-3 text-sm flex gap-2" data-testid="audit-delete-warning">
          <AlertTriangle className="h-4 w-4 mt-0.5 flex-shrink-0" />
          <span>Exclusão/recriação fica apenas em revisão. O robô não apaga produtos sem uma aprovação operacional separada.</span>
        </div>
        {reconnectMessage ? (
          <div className="border border-rose-200 bg-rose-50 text-rose-800 p-3 text-sm" data-testid="audit-bling-reconnect-alert">
            {reconnectMessage}
          </div>
        ) : null}
        {loadError ? (
          <div className="border border-rose-200 bg-rose-50 text-rose-800 p-3 text-sm" data-testid="audit-load-error">
            {loadError}
          </div>
        ) : null}
      </section>

      <section className="border border-border bg-white" data-testid="audit-issues-card">
        <div className="px-4 py-3 border-b border-border flex flex-col md:flex-row md:items-center md:justify-between gap-3">
          <div className="font-semibold text-sm flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-[#EE7B22]" />Itens encontrados</div>
          <select data-testid="audit-kind-filter" value={kind} onChange={(e) => setKind(e.target.value)} className="border border-border px-3 py-2 text-sm">
            <option value="all">Todos</option>
            <option value="safe">Correções seguras</option>
            <option value="ai">Precisa IA/campos</option>
            <option value="delete">Revisar exclusão</option>
          </select>
        </div>
        {issues.length === 0 ? (
          <div className="p-6 text-sm text-muted-foreground" data-testid="audit-empty-state">Nenhuma prévia gerada ainda ou filtro sem itens.</div>
        ) : (
          <div className="divide-y divide-border">
            {issues.map((issue) => <Issue key={issue.id} issue={issue} />)}
          </div>
        )}
      </section>
    </div>
  );
}

function Metric({ label, value, tone = "zinc", testid }) {
  const colors = { zinc: "text-zinc-900", emerald: "text-emerald-600", amber: "text-amber-600", rose: "text-rose-600" };
  return <div className="p-4" data-testid={testid}><div className="label-overline">{label}</div><div className={`font-display text-2xl font-bold ${colors[tone]}`}>{value}</div></div>;
}

function ActionButton({ children, icon: Icon, primary, disabled, onClick, testid }) {
  return (
    <button data-testid={testid} disabled={disabled} onClick={onClick} className={`inline-flex items-center gap-2 px-4 py-2 text-sm font-medium border disabled:opacity-50 transition-colors ${primary ? "bg-[#EE7B22] border-[#EE7B22] text-white hover:bg-[#d96d1c]" : "bg-white border-border hover:bg-zinc-50"}`}>
      <Icon className="h-4 w-4" />{children}
    </button>
  );
}

function Issue({ issue }) {
  return (
    <div className="p-4 text-sm" data-testid={`audit-issue-${issue.sku}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono font-semibold">{issue.sku}</span>
        <span className="text-zinc-500">{issue.source}</span>
        {issue.status ? <span className="text-zinc-500">{issue.status}</span> : null}
        {issue.delete_review_required ? <Badge tone="rose">revisar exclusão</Badge> : null}
        {issue.safe_actions?.length ? <Badge tone="emerald">correção segura</Badge> : null}
        {issue.needs_ai ? <Badge tone="amber">IA/campos</Badge> : null}
      </div>
      <div className="mt-1 font-medium break-words">{issue.name}</div>
      <div className="mt-2 grid gap-2 md:grid-cols-3 text-xs text-zinc-600">
        <div>Marca atual: <strong>{issue.current_brand || "—"}</strong></div>
        <div>Marca sugerida: <strong>{issue.desired_brand || "—"}</strong></div>
        <div>Produto Bling: <strong>{issue.product_id}</strong></div>
      </div>
      {issue.field_gaps?.length ? <div className="mt-2 text-xs text-amber-700">Faltando: {issue.field_gaps.join(", ")}</div> : null}
      {issue.delete_reasons?.length ? <div className="mt-2 text-xs text-rose-700">Motivo revisão: {issue.delete_reasons.join("; ")}</div> : null}
    </div>
  );
}

function Badge({ children, tone }) {
  const styles = { rose: "bg-rose-50 text-rose-700 border-rose-200", emerald: "bg-emerald-50 text-emerald-700 border-emerald-200", amber: "bg-amber-50 text-amber-700 border-amber-200" };
  return <span className={`border px-2 py-0.5 ${styles[tone]}`}>{children}</span>;
}