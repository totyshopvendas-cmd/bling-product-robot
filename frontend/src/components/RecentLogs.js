import { ScrollText } from "lucide-react";

const DOT = { success: "bg-emerald-500", warning: "bg-amber-500", error: "bg-rose-500", info: "bg-zinc-400" };
const fmt = (iso) => (iso ? new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");

export const RecentLogs = ({ items }) => (
  <section className="space-y-2" data-testid="recent-logs">
    <div className="flex items-center gap-2 font-display font-bold">
      <ScrollText className="h-4 w-4 text-[#EE7B22]" /> O que o robô fez por último
    </div>
    <ul className="border border-border bg-white divide-y divide-border max-h-96 overflow-y-auto">
      {items.length === 0 && <li className="p-3 text-xs text-muted-foreground">Sem atividades registradas ainda.</li>}
      {items.map((l, i) => (
        <li key={`${l.created_at}-${i}`} className="flex items-start gap-2 px-3 py-2 text-xs">
          <span className={`mt-1.5 h-2 w-2 rounded-full shrink-0 ${DOT[l.level] || DOT.info}`} />
          <span className="font-mono text-zinc-400 shrink-0">{fmt(l.created_at)}</span>
          <span className="text-zinc-700 break-words">{l.message}</span>
        </li>
      ))}
    </ul>
  </section>
);
