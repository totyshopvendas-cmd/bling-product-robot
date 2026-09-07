import { Link } from "react-router-dom";
import { ListChecks, RefreshCw, Bot, Loader2, CheckCircle2, AlertTriangle, PauseCircle } from "lucide-react";

const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—");

const Bar = ({ value, total }) => {
  const pct = total > 0 ? Math.min(100, Math.round((value / total) * 100)) : 0;
  return (
    <div className="w-full h-1.5 bg-zinc-100 rounded-sm overflow-hidden">
      <div className="h-full bg-[#EE7B22] transition-all" style={{ width: `${pct}%` }} />
    </div>
  );
};

const LiveCard = ({ testId, to, icon: Icon, title, active, status, children }) => (
  <Link
    to={to}
    data-testid={testId}
    className={`block border bg-white p-4 space-y-2 transition-colors hover:border-[#EE7B22] ${active ? "border-[#EE7B22]" : "border-border"}`}
  >
    <div className="flex items-center justify-between">
      <div className="flex items-center gap-2 font-display font-bold text-sm">
        <Icon className="h-4 w-4 text-[#EE7B22]" /> {title}
      </div>
      <span className={`inline-flex items-center gap-1 text-[11px] font-semibold px-2 py-0.5 rounded-sm ${
        active ? "bg-orange-50 text-[#C9651A]" : "bg-zinc-100 text-zinc-600"}`}>
        {active ? <Loader2 className="h-3 w-3 animate-spin" /> : <PauseCircle className="h-3 w-3" />} {status}
      </span>
    </div>
    <div className="text-xs text-zinc-700 space-y-1.5">{children}</div>
  </Link>
);

export const ActivityNow = ({ data }) => {
  const job = data?.bulk_job || {};
  const sync = data?.stock_sync || {};
  const last = sync.last_run || {};
  const worker = data?.worker || {};
  const jd = data?.johndrop_ids || {};
  const jobRunning = job.state === "running";
  const jobLabel = job.mode === "supplier_stores" ? "Fornecedor + Multiloja" : "Enriquecimento";

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-3" data-testid="activity-now">
      <LiveCard testId="live-bulk-job" to="/bling-lote" icon={ListChecks} title="Lote de produtos" active={jobRunning}
        status={jobRunning ? (job.phase === "collecting" ? "varrendo catálogo" : "processando") : job.state === "done" ? "concluído" : job.state === "idle" ? "parado" : job.state}>
        {job.state === "idle" ? (
          <div className="text-muted-foreground">Nenhum lote rodando. Inicie em "Enriquecer em Lote".</div>
        ) : (
          <>
            <div>{jobLabel} · {job.order === "desc" ? "novo → antigo" : "antigo → novo"}{job.resumed ? " · retomado" : ""}</div>
            <Bar value={job.completed} total={job.total} />
            <div className="flex justify-between">
              <span><strong>{job.completed}</strong> / {job.total} produtos</span>
              <span><span className="text-emerald-700">{job.success} ok</span> · <span className="text-rose-700">{job.errors} erros</span></span>
            </div>
            {jobRunning && job.current_sku && <div className="font-mono text-[#C9651A]">→ agora: {job.current_sku}</div>}
            {job.missing_ids_count > 0 && (
              <div className="text-amber-700 flex items-center gap-1" data-testid="live-missing-ids">
                <AlertTriangle className="h-3 w-3" /> {job.missing_ids_count} sem ID JohnDrop
              </div>
            )}
          </>
        )}
      </LiveCard>

      <LiveCard testId="live-stock-sync" to="/estoque-sync" icon={RefreshCw} title="Sync de Estoque" active={sync.running}
        status={sync.running ? (last.phase_label || "rodando") : last.status === "done" ? "concluído" : last.status === "error" ? "falhou" : last.status === "interrupted" ? "interrompido" : "parado"}>
        {sync.running ? (
          <>
            <div>Etapa: <strong>{last.phase_label || "Iniciando"}</strong></div>
            {last.phase === "aplicando_bling" && (
              <>
                <Bar value={last.processed || 0} total={last.total || 0} />
                <div>SKU <strong>{last.processed || 0}</strong> de {last.total || 0}{last.current_sku ? ` · ${last.current_sku}` : ""}</div>
                <div>{last.stock_updates || 0} estoque · {last.price_updates || 0} preço alterados</div>
              </>
            )}
          </>
        ) : (
          <>
            <div>Última execução: <strong>{fmtTime(last.finished_at || last.started_at)}</strong></div>
            {last.status === "done" && (
              <div>{last.total || 0} SKUs · <span className="text-emerald-700">{last.stock_updates || 0} estoque</span> · <span className="text-blue-700">{last.price_updates || 0} preço</span> · {last.unchanged ?? 0} já iguais</div>
            )}
            <div className="text-muted-foreground" data-testid="live-sync-schedule">
              {sync.schedule?.enabled ? `Automático todo dia às ${sync.schedule.time} · próximo: ${fmtTime(sync.schedule.next_run_at)}` : "Agendamento diário desligado"}
            </div>
          </>
        )}
      </LiveCard>

      <LiveCard testId="live-worker" to="/progresso" icon={Bot} title="Robô automático (novos produtos)" active={(worker.processing || 0) > 0}
        status={worker.running ? ((worker.processing || 0) > 0 ? "enriquecendo" : "vigiando") : "desligado"}>
        <div><strong>{worker.pending || 0}</strong> na fila · <strong>{worker.processing || 0}</strong> em andamento · {worker.done || 0} concluídos</div>
        {worker.current_skus?.length > 0 && <div className="font-mono text-[#C9651A]">→ {worker.current_skus.join(", ")}</div>}
        <div className="text-muted-foreground">
          IDs JohnDrop: <strong>{jd.total ?? "—"}</strong> mapeados{jd.pending_without_id ? ` · ${jd.pending_without_id} aguardando ID` : ""}
          {jd.running ? " · lendo Meus Produtos…" : ""}
        </div>
        <div className="text-muted-foreground flex items-center gap-1">
          {worker.running ? <CheckCircle2 className="h-3 w-3 text-emerald-600" /> : <AlertTriangle className="h-3 w-3 text-rose-600" />}
          última checagem {fmtTime(worker.last_tick)}
        </div>
      </LiveCard>
    </div>
  );
};
