import { useState } from "react";
import { ArrowLeft, ArrowRight, Download, Loader2, RefreshCw, Search, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSupplierAudit } from "@/hooks/useSupplierAudit";
import { SupplierAuditItem, auditDate, auditLabels } from "@/components/SupplierAuditItem";

export default function SupplierAudit({ kind }) {
  const audit = useSupplierAudit(kind);
  const [skus, setSkus] = useState("");
  const stock = kind === "stock";
  const states = stock ? ["aligned", "divergent", "unknown", "not_found"] : ["duplicates", "clear", "unknown", "not_found"];
  const busy = audit.starting || audit.run?.status === "running";
  const skuList = skus.split(/[\n,;]+/).map(s => s.trim()).filter(Boolean);
  return <div className="max-w-6xl space-y-7" data-testid={`audit-${kind}-page`}>
    <header className="flex flex-wrap justify-between items-start gap-4">
      <div className="min-w-0"><div className="label-overline mb-2">JohnDrop / Bling</div><h1 className="text-3xl font-display font-bold" data-testid="audit-title">{stock ? "Estoque zerado" : "Imagens repetidas"}</h1>
        <p className="text-sm text-muted-foreground mt-2" data-testid="audit-readonly-notice">{stock ? "Somente leitura · nenhum saldo será alterado" : "Galerias preservadas · nenhuma foto será excluída automaticamente"}</p></div>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" data-testid="audit-refresh" onClick={audit.load} title="Atualizar relatório salvo"><RefreshCw className="h-4 w-4" /></Button>
        <Button data-testid="audit-run" disabled={busy || (!stock && skuList.length > 20)} onClick={() => audit.start(stock ? [] : skuList)} className="gap-2">{busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}{busy ? "Conferindo…" : "Nova conferência"}</Button>
      </div>
    </header>
    {!stock && <section className="border-y py-5 space-y-3">
      <label htmlFor="audit-skus" className="block text-sm font-medium">SKUs a conferir (até 20)</label>
      <textarea id="audit-skus" data-testid="audit-skus-input" value={skus} onChange={e => setSkus(e.target.value)} rows={2} className="w-full border rounded-sm p-3 text-sm bg-white" placeholder="R36S, AL-8297, KA-8705" />
      <p className="text-xs text-muted-foreground" data-testid="audit-image-scope">Sem lista: até 20 SKUs recentes do cache JohnDrop, incluindo suas variações.</p>
      {skuList.length > 20 && <p role="alert" data-testid="audit-sku-limit" className="text-sm text-rose-700">Informe no máximo 20 SKUs por conferência.</p>}
      <p data-testid="audit-removal-limitation" className="text-sm text-amber-900">O Bling não documenta exclusão individual segura de fotos pela API. As cópias idênticas ficam identificadas para remoção no painel Bling, sem arriscar as demais fotos.</p>
    </section>}
    {stock && <p className="border-l-2 border-amber-400 pl-4 text-sm text-zinc-600" data-testid="audit-stock-note">Enriquecimento concluído não confirma estoque sincronizado. A conferência usa Meus Produtos na JohnDrop e saldos físico e virtual no Bling, com pai e variações separados.</p>}
    {audit.error && <div role="alert" data-testid="audit-error" className="border border-rose-200 p-4 text-sm text-rose-700">{audit.error}</div>}
    {audit.loading && <p data-testid="audit-loading" className="text-sm text-muted-foreground">Carregando relatório…</p>}
    {audit.run && <section className="space-y-4" data-testid="audit-run-summary">
      <div className="flex flex-wrap justify-between gap-3 text-sm">
        <div><p data-testid="audit-run-date">Conferência: {auditDate(audit.run.started_at)}</p><p className="text-xs text-muted-foreground mt-1" data-testid="audit-run-scope">{stock ? `${audit.run.supplier_total ?? "—"} SKUs lidos na JohnDrop` : `${audit.run.skus?.length ?? "—"} SKUs selecionados`}</p></div>
        <Button variant="outline" data-testid="audit-export" onClick={audit.download} disabled={busy || audit.exporting} className="gap-2"><Download className="w-4 h-4" />{audit.exporting ? "Exportando…" : "Exportar CSV"}</Button>
      </div>
      {busy && <p role="status" data-testid="audit-progress" className="text-sm text-orange-700">{audit.run.progress}</p>}
      {audit.run.error && <p role="alert" data-testid="audit-run-error" className="text-sm text-rose-700">{audit.run.error}</p>}
      {!busy && !audit.run.complete && <p data-testid="audit-incomplete" className="text-sm text-amber-800">Leitura incompleta. Este relatório não confirma todos os produtos.</p>}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 border-y py-4">{states.map(state => <div key={state} data-testid={`audit-count-${state}`}><span className="block text-xs text-muted-foreground">{auditLabels[state]}</span><strong className="text-2xl font-display">{audit.run.counts?.[state] || 0}</strong></div>)}</div>
      <div className="flex flex-wrap gap-3">
        <div className="relative flex-1 min-w-0"><Search className="absolute left-3 top-3 w-4 h-4 text-zinc-400" /><Input data-testid="audit-search" aria-label="Pesquisar SKU" value={audit.search} onChange={e => audit.setSearch(e.target.value)} placeholder="Pesquisar SKU" className="pl-9" /></div>
        <select data-testid="audit-filter" aria-label="Filtrar situação" value={audit.filter} onChange={e => audit.setFilter(e.target.value)} className="border bg-white rounded-sm px-3 py-2 text-sm max-w-full"><option value="all">Todos</option>{states.map(s => <option key={s} value={s}>{auditLabels[s]}</option>)}</select>
      </div>
      <div data-testid="audit-items">{audit.items.map(item => <SupplierAuditItem key={item.id} item={item} kind={kind} />)}</div>
      {!audit.items.length && <p data-testid="audit-empty-items" className="text-sm text-muted-foreground py-7">{busy ? "Aguardando resultados…" : "Nenhum item neste filtro. Confira a data e a cobertura da leitura acima."}</p>}
      <div className="flex items-center justify-between gap-2 text-sm"><span data-testid="audit-pagination-count">{audit.total} itens</span><div className="flex gap-2"><Button data-testid="audit-prev" variant="outline" title="Página anterior" disabled={!audit.offset} onClick={() => audit.setOffset(Math.max(0, audit.offset - 50))}><ArrowLeft className="w-4 h-4" /></Button><Button data-testid="audit-next" variant="outline" title="Próxima página" disabled={audit.offset + 50 >= audit.total} onClick={() => audit.setOffset(audit.offset + 50)}><ArrowRight className="w-4 h-4" /></Button></div></div>
    </section>}
    {!audit.loading && !audit.run && !audit.error && <p data-testid="audit-no-run" className="border-t py-10 text-sm text-muted-foreground">Nenhuma conferência realizada.</p>}
  </div>;
}