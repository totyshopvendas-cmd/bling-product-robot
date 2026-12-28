import { AlertTriangle, CheckCircle2, Image as ImageIcon, Package } from "lucide-react";

export const auditLabels = { aligned: "Zero confirmado", divergent: "Divergente", unknown: "Não confirmado", not_found: "Não cadastrado", duplicates: "Fotos idênticas", clear: "Sem repetição confirmada" };
export const auditDate = (value) => value ? new Date(value).toLocaleString("pt-BR") : "Não confirmada";
const quantity = (value) => value === null || value === undefined ? "Não confirmado" : String(value);

export const SupplierAuditItem = ({ item, kind }) => {
  const prefix = `audit-item-${item.id}`;
  const good = ["aligned", "clear"].includes(item.state);
  return <article data-testid={prefix} className="py-5 border-b space-y-3 min-w-0">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="flex gap-3 min-w-0">
        {kind === "stock" ? <Package className="h-5 w-5 mt-1 shrink-0 text-zinc-400" /> : <ImageIcon className="h-5 w-5 mt-1 shrink-0 text-zinc-400" />}
        <div className="min-w-0"><h2 data-testid={`${prefix}-sku`} className="font-mono font-semibold break-all">{item.sku}</h2>
          <p data-testid={`${prefix}-name`} className="text-sm text-muted-foreground break-words">{item.name}</p>
          {item.parent_sku && <p data-testid={`${prefix}-parent`} className="text-xs text-muted-foreground">Pai: {item.parent_sku}</p>}
        </div>
      </div>
      <span data-testid={`${prefix}-state`} className={`inline-flex items-center gap-1.5 text-xs font-medium ${good ? "text-emerald-700" : "text-amber-800"}`}>
        {good ? <CheckCircle2 className="w-4 h-4" /> : <AlertTriangle className="w-4 h-4" />}{auditLabels[item.state] || item.state}
      </span>
    </div>
    <div className="grid sm:grid-cols-2 gap-3 text-sm">
      {kind === "stock" && <div><p data-testid={`${prefix}-supplier-stock`}>JohnDrop: <strong>{quantity(item.supplier_stock)}</strong></p><p data-testid={`${prefix}-supplier-date`} className="text-xs text-muted-foreground mt-1">Leitura: {auditDate(item.supplier_observed_at)}</p></div>}
      {kind === "images" && <div data-testid={`${prefix}-images`}>{item.image_count ?? "?"} fotos · <strong>{item.duplicate_count ?? "?"} cópias repetidas</strong>{item.unconfirmed_images?.length > 0 && <span className="block text-amber-800">{item.unconfirmed_images.length} fotos não verificadas</span>}</div>}
      <div><p data-testid={`${prefix}-bling-id`}>Bling {item.product_id ? `#${item.product_id}` : "—"}</p><p data-testid={`${prefix}-bling-date`} className="text-xs text-muted-foreground mt-1">Leitura: {auditDate(item.bling_observed_at)}</p></div>
    </div>
    {item.balances?.length > 0 && <details data-testid={`${prefix}-balances`} className="text-sm" open={item.balances.length === 1}>
      <summary data-testid={`${prefix}-balances-toggle`} className="cursor-pointer text-zinc-700 hover:text-orange-700 transition-colors">Saldos no Bling · {item.balances.length} IDs</summary>
      <div className="mt-2 space-y-2">{item.balances.map(b => <div key={b.product_id} data-testid={`${prefix}-balance-${b.product_id}`} className="flex flex-wrap gap-x-5 gap-y-1 border-l-2 pl-3 text-xs">
        <span>{b.kind === "parent" ? "Produto/pai" : "Variação"} #{b.product_id}</span><span>Físico: <strong>{quantity(b.physical)}</strong></span><span>Virtual: <strong>{quantity(b.virtual)}</strong></span>
      </div>)}</div>
    </details>}
    {item.duplicate_groups?.map((group, index) => <p key={index} data-testid={`${prefix}-duplicate-group-${index}`} className="text-sm text-amber-800">Fotos {group.join(", ")}: pixels idênticos; manter a primeira.</p>)}
    <p data-testid={`${prefix}-reason`} className="text-xs text-muted-foreground break-words">{item.reason}</p>
  </article>;
};