import { useEffect, useState, useCallback } from "react";
import { endpoints } from "@/lib/api";
import { logger } from "@/lib/logger";
import { Trash2, RefreshCw } from "lucide-react";
import { toast } from "sonner";

const LEVEL_COLORS = {
  success: "bg-emerald-50 border-emerald-200 text-emerald-800",
  error: "bg-rose-50 border-rose-200 text-rose-800",
  warning: "bg-amber-50 border-amber-200 text-amber-800",
  info: "bg-zinc-50 border-zinc-200 text-zinc-700",
};

const AUTO_REFRESH_INTERVAL_MS = 4000;

export default function LogsPage() {
  const [logs, setLogs] = useState([]);
  const [filter, setFilter] = useState("all");

  const load = useCallback(async () => {
    try {
      const { data } = await endpoints.robotLogs(200);
      setLogs(data);
    } catch (err) {
      logger.error("Failed to load logs:", err);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, AUTO_REFRESH_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const clearAll = async () => {
    if (!window.confirm("Limpar todos os logs?")) return;
    try {
      await endpoints.robotLogsClear();
      toast.success("Logs apagados");
      load();
    } catch (e) {
      const detail = e?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Falha ao limpar logs");
    }
  };

  const visible = filter === "all" ? logs : logs.filter((l) => l.level === filter);

  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <div className="label-overline mb-1">Histórico</div>
          <h1 className="font-display text-3xl font-bold tracking-tighter">Logs do Robô</h1>
        </div>
        <div className="flex items-center gap-2">
          <button
            data-testid="logs-refresh"
            onClick={load}
            className="border border-border text-sm px-3 py-2 rounded-sm hover:bg-zinc-50 inline-flex items-center gap-2"
          >
            <RefreshCw className="h-4 w-4" /> Atualizar
          </button>
          <button
            data-testid="logs-clear"
            onClick={clearAll}
            className="border border-rose-300 text-rose-600 text-sm px-3 py-2 rounded-sm hover:bg-rose-50 inline-flex items-center gap-2"
          >
            <Trash2 className="h-4 w-4" /> Limpar
          </button>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        {["all", "success", "error", "warning", "info"].map((f) => (
          <button
            key={f}
            data-testid={`filter-${f}`}
            onClick={() => setFilter(f)}
            className={`text-xs px-3 py-1.5 rounded-sm border uppercase font-semibold tracking-wider ${
              filter === f ? "bg-[#EE7B22] text-white border-[#EE7B22]" : "border-border hover:bg-zinc-50"
            }`}
          >
            {f === "all" ? "Todos" : f}
          </button>
        ))}
      </div>

      <div className="border border-border bg-white divide-y divide-border" data-testid="logs-list">
        {visible.length === 0 ? (
          <div className="px-6 py-16 text-center text-sm text-muted-foreground">
            Nenhum log para este filtro.
          </div>
        ) : (
          visible.map((log) => (
            <div key={log.id} className="px-6 py-4 grid grid-cols-12 gap-4 text-sm">
              <div className="col-span-2 font-mono text-xs text-muted-foreground">
                {new Date(log.created_at).toLocaleString("pt-BR")}
              </div>
              <div className="col-span-1">
                <span className={`text-[10px] px-2 py-0.5 rounded-sm uppercase font-semibold border ${LEVEL_COLORS[log.level] || LEVEL_COLORS.info}`}>
                  {log.level}
                </span>
              </div>
              <div className="col-span-9 min-w-0">
                <div className="font-medium">{log.message}</div>
                {log.cleaned_title && (
                  <div className="font-mono text-xs text-muted-foreground mt-1 truncate">
                    → {log.cleaned_title} {log.sale_price ? `· R$ ${log.sale_price}` : ""}
                  </div>
                )}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
