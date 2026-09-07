import { useState } from "react";
import { Bell, CheckCheck, X, AlertTriangle, CheckCircle2, Info, XCircle, ChevronDown } from "lucide-react";
import { endpoints } from "@/lib/api";

const ICON = {
  success: <CheckCircle2 className="h-4 w-4 text-emerald-600" />,
  warning: <AlertTriangle className="h-4 w-4 text-amber-600" />,
  error: <XCircle className="h-4 w-4 text-rose-600" />,
  info: <Info className="h-4 w-4 text-blue-600" />,
};

const fmt = (iso) => (iso ? new Date(iso).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "");

const Notice = ({ n, onRead }) => {
  const [open, setOpen] = useState(false);
  const missing = n.details?.missing_ids || [];
  return (
    <li className="border border-border bg-white p-3" data-testid={`notice-${n.id}`}>
      <div className="flex items-start gap-3">
        <div className="mt-0.5">{ICON[n.level] || ICON.info}</div>
        <div className="flex-1 min-w-0">
          <div className="text-sm font-semibold text-zinc-900">{n.title}</div>
          <div className="text-xs text-zinc-700 mt-0.5">{n.message}</div>
          <div className="text-[11px] text-muted-foreground mt-1">{fmt(n.created_at)}</div>
          {missing.length > 0 && (
            <div className="mt-2">
              <button type="button" data-testid={`notice-toggle-missing-${n.id}`} onClick={() => setOpen((v) => !v)}
                className="text-xs inline-flex items-center gap-1 text-amber-800 hover:underline">
                <ChevronDown className={`h-3 w-3 transition-transform ${open ? "rotate-180" : ""}`} />
                {open ? "Ocultar" : "Ver"} os {n.details.missing_ids_count ?? missing.length} SKUs sem ID JohnDrop
              </button>
              {open && (
                <div className="mt-1 flex flex-wrap gap-1" data-testid={`notice-missing-list-${n.id}`}>
                  {missing.map((sku) => (
                    <span key={sku} className="font-mono text-[11px] px-1.5 py-0.5 bg-amber-50 border border-amber-200 text-amber-900">{sku}</span>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
        <button type="button" data-testid={`notice-dismiss-${n.id}`} onClick={() => onRead(n.id)}
          className="text-zinc-400 hover:text-zinc-900" title="Marcar como lido">
          <X className="h-4 w-4" />
        </button>
      </div>
    </li>
  );
};

export const NoticeList = ({ items, onChanged }) => {
  const read = async (id) => { await endpoints.notificationRead(id); onChanged?.(); };
  const readAll = async () => { await endpoints.notificationsReadAll(); onChanged?.(); };
  return (
    <section className="space-y-2" data-testid="notice-list">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 font-display font-bold">
          <Bell className="h-4 w-4 text-[#EE7B22]" /> Avisos
          {items.length > 0 && <span className="text-[11px] px-1.5 py-0.5 bg-[#EE7B22] text-white rounded-sm">{items.length}</span>}
        </div>
        {items.length > 0 && (
          <button type="button" data-testid="notices-read-all" onClick={readAll}
            className="text-xs inline-flex items-center gap-1 border border-border px-2 py-1 hover:bg-zinc-50">
            <CheckCheck className="h-3 w-3" /> Marcar todos como lidos
          </button>
        )}
      </div>
      {items.length === 0 ? (
        <div className="text-xs text-muted-foreground border border-dashed border-border p-3">
          Nenhum aviso novo. Quando um lote ou o Sync de Estoque terminar, o resultado aparece aqui.
        </div>
      ) : (
        <ul className="space-y-2 max-h-96 overflow-y-auto pr-1">
          {items.map((n) => <Notice key={n.id} n={n} onRead={read} />)}
        </ul>
      )}
    </section>
  );
};
