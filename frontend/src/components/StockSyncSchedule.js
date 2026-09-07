import { useEffect, useState } from "react";
import { CalendarClock, Save, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { endpoints } from "@/lib/api";

const fmt = (iso) => (iso ? new Date(iso).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—");

export const StockSyncSchedule = () => {
  const [sched, setSched] = useState(null);
  const [enabled, setEnabled] = useState(false);
  const [time, setTime] = useState("06:00");
  const [saving, setSaving] = useState(false);

  const load = async () => {
    try {
      const { data } = await endpoints.stockSyncSchedule();
      setSched(data);
      setEnabled(Boolean(data.enabled));
      setTime(data.time || "06:00");
    } catch { /* ignore */ }
  };
  useEffect(() => { load(); }, []);

  const save = async () => {
    setSaving(true);
    try {
      const { data } = await endpoints.saveStockSyncSchedule({ enabled, time, tz: "America/Sao_Paulo" });
      setSched(data);
      toast.success(enabled ? `Sync automático ligado — todo dia às ${data.time}` : "Sync automático desligado");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Erro ao salvar agendamento");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="border border-border bg-white p-4 space-y-3" data-testid="stock-sync-schedule-card">
      <div className="flex items-center gap-2 font-display font-bold text-sm">
        <CalendarClock className="h-4 w-4 text-[#EE7B22]" /> Rodar sozinho todo dia
      </div>
      <p className="text-xs text-muted-foreground">
        No horário escolhido (horário de Brasília) o robô entra na JohnDrop, lê o estoque e o preço de <strong>todos</strong> os
        produtos de "Meus Produtos" + Alertas e ajusta no Bling <strong>somente os SKUs que mudaram</strong>. Produtos que não
        existem na JohnDrop não são tocados.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <label className="inline-flex items-center gap-2 text-sm cursor-pointer">
          <input type="checkbox" data-testid="schedule-enabled" checked={enabled} onChange={(e) => setEnabled(e.target.checked)}
            className="h-4 w-4 accent-[#EE7B22]" />
          Ativar agendamento diário
        </label>
        <input type="time" data-testid="schedule-time" value={time} onChange={(e) => setTime(e.target.value)}
          className="text-sm border border-border rounded-sm px-2 py-1.5 font-mono focus:outline-none focus:ring-2 focus:ring-[#EE7B22]" />
        <button type="button" data-testid="schedule-save" onClick={save} disabled={saving}
          className="inline-flex items-center gap-2 bg-zinc-900 text-white text-sm px-3 py-1.5 rounded-sm hover:bg-zinc-700 disabled:opacity-50">
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />} Salvar
        </button>
      </div>
      <div className="text-xs text-zinc-700" data-testid="schedule-status">
        {sched?.enabled
          ? <>Ligado · próxima execução: <strong>{fmt(sched.next_run_at)}</strong>{sched.last_auto_run_at ? <> · última automática: {fmt(sched.last_auto_run_at)}</> : null}</>
          : "Desligado — o sync só roda quando você clica em \"Rodar agora\"."}
      </div>
    </div>
  );
};
