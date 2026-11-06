import { Download, Square, Play } from "lucide-react";
import { Button } from "@/components/ui/button";

const labels = { running: "Preparando arquivos", pausing: "Parando após o item atual", paused: "Pausado", completed: "Preparado para revisão", error: "Há itens com falha" };

export const ExportJobStatus = ({ job, busy, onAction, onDownload }) => {
  if (!job) return null;
  const active = ["running", "pausing"].includes(job.status);
  return <section className="space-y-4 border-t pt-5 min-w-0" data-testid="export-job-status">
    <div className="flex flex-wrap gap-3 justify-between items-start">
      <div><h2 className="font-semibold text-base" data-testid="export-job-state">{labels[job.status] || job.status}</h2>
        <p className="mt-1 text-sm text-muted-foreground" data-testid="export-job-progress">{job.processed || 0} / {job.total || job.skus?.length || 0} produtos</p></div>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" data-testid="export-job-stop" disabled={busy || job.status !== "running"} onClick={() => onAction("stop")}><Square className="h-4 w-4 mr-2" />Parar</Button>
        <Button variant="outline" data-testid="export-job-resume" disabled={busy || !["paused", "error"].includes(job.status)} onClick={() => onAction("resume")}><Play className="h-4 w-4 mr-2" />Retomar</Button>
      </div>
    </div>
    <progress className="w-full h-2 accent-[#EE7B22]" data-testid="export-job-progress-bar" value={job.processed || 0} max={job.total || job.skus?.length || 1} />
    {job.current && <p className="font-mono text-xs break-all" data-testid="export-job-current">{job.current}</p>}
    {job.message && <p className="text-sm" data-testid="export-job-message">{job.message}</p>}
    <div className="flex flex-wrap gap-2">
      {(job.destinations || []).map(dest => <Button key={dest.id} variant="outline" className="max-w-full h-auto py-2 text-left whitespace-normal" data-testid={`export-file-${dest.id}`} disabled={active || busy} onClick={() => onDownload(dest.id)}>
        <Download className="h-4 w-4 mr-2 shrink-0" /><span className="break-words min-w-0">{dest.name} · revisar</span></Button>)}
      <Button variant="outline" data-testid="export-pending-download" disabled={active || busy} onClick={() => onDownload("pending")}><Download className="h-4 w-4 mr-2" />Pendências</Button>
    </div>
    <div className="divide-y border-y" data-testid="export-pending-list">
      {(job.items || []).map((item, i) => <details key={item.sku} className="py-3 min-w-0" data-testid={`export-item-${i}`}>
        <summary className="cursor-pointer text-sm break-words" data-testid={`export-item-toggle-${i}`}><strong>{item.sku}</strong> · {item.status === "error" ? "Falha" : item.status === "filtered" ? "Excluído pelo filtro" : "Revisão pendente"} · {item.source === "bling" ? "Bling" : "Cache"}</summary>
        {item.error && <p className="mt-2 text-sm text-rose-700 break-words" data-testid={`export-item-error-${i}`}>{item.error}</p>}
        {(item.checks || []).map(check => <div key={check.destination} className="mt-3 text-xs" data-testid={`export-check-${i}-${check.destination}`}><strong>{check.name}</strong>
          <ul className="mt-2 list-disc pl-4 space-y-1 break-words">{check.issues.map((issue, j) => <li key={j} data-testid={`export-issue-${i}-${check.destination}-${j}`}>{issue.sku ? `${issue.sku}: ` : ""}{issue.field} — {issue.reason}</li>)}</ul></div>)}
      </details>)}
    </div>
  </section>;
};