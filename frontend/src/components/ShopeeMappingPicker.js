import { useEffect, useState } from "react";
import { endpoints } from "@/lib/api";
import { toast } from "sonner";
import { Loader2, Search } from "lucide-react";

export const ShopeeMappingPicker = ({ mapping, onSaved }) => {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [items, setItems] = useState([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return undefined;
    const t = setTimeout(async () => {
      try {
        const { data } = await endpoints.shopeeSearchCategories(q, 20);
        setItems(data.items || []);
      } catch {
        setItems([]);
      }
    }, 300);
    return () => clearTimeout(t);
  }, [q, open]);

  const choose = async (cat) => {
    setBusy(true);
    try {
      await endpoints.shopeeSetManualMapping(mapping.bling_category_id, cat.category_id);
      toast.success(`Categoria vinculada: ${cat.path}`);
      setOpen(false);
      onSaved?.();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Erro ao vincular categoria");
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <button
        type="button"
        data-testid={`pick-mapping-${mapping.bling_category_id}`}
        onClick={() => setOpen(true)}
        className="text-xs px-2 py-1 border border-zinc-300 bg-white hover:bg-zinc-50"
      >
        Escolher manualmente
      </button>
    );
  }

  return (
    <div className="mt-2 border border-zinc-200 bg-zinc-50 p-2 space-y-2" data-testid={`mapping-picker-${mapping.bling_category_id}`}>
      <div className="flex items-center gap-2">
        <Search className="h-3.5 w-3.5 text-zinc-500" />
        <input
          autoFocus
          data-testid={`mapping-search-${mapping.bling_category_id}`}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Buscar categoria folha da Shopee…"
          className="flex-1 text-xs border border-border px-2 py-1.5 bg-white focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
        />
        <button type="button" onClick={() => setOpen(false)} className="text-xs text-zinc-500 hover:text-zinc-900">Fechar</button>
      </div>
      <div className="max-h-44 overflow-auto space-y-1">
        {items.length === 0 && <div className="text-xs text-muted-foreground px-1">Nenhuma categoria encontrada.</div>}
        {items.map((cat) => (
          <button
            key={cat.category_id}
            type="button"
            disabled={busy}
            data-testid={`mapping-option-${mapping.bling_category_id}-${cat.category_id}`}
            onClick={() => choose(cat)}
            className="w-full text-left text-xs px-2 py-1.5 bg-white border border-zinc-200 hover:border-[#EE7B22] disabled:opacity-50 flex items-center gap-2"
          >
            {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
            <span className="truncate">{cat.path}</span>
          </button>
        ))}
      </div>
    </div>
  );
};
