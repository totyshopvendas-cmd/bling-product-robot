import { ArrowDownWideNarrow, ArrowUpNarrowWide } from "lucide-react";

export const OrderPicker = ({ value, onChange, idPrefix = "order" }) => (
  <div className="flex flex-col gap-1">
    <span className="label-overline">Ordem de processamento</span>
    <div className="grid grid-cols-2 gap-2">
      {[
        { id: "asc", label: "Antigo → Novo", hint: "começa pelos mais antigos", Icon: ArrowUpNarrowWide },
        { id: "desc", label: "Novo → Antigo", hint: "começa pelos mais recentes", Icon: ArrowDownWideNarrow },
      ].map(({ id, label, hint, Icon }) => (
        <button
          key={id}
          type="button"
          data-testid={`${idPrefix}-${id}`}
          onClick={() => onChange(id)}
          className={`text-left border px-3 py-2 rounded-sm transition-colors ${
            value === id ? "border-[#EE7B22] bg-orange-50" : "border-border hover:bg-zinc-50"
          }`}
        >
          <div className="flex items-center gap-2 text-sm font-medium">
            <Icon className="h-4 w-4" /> {label}
          </div>
          <div className="text-xs text-muted-foreground">{hint}</div>
        </button>
      ))}
    </div>
  </div>
);
