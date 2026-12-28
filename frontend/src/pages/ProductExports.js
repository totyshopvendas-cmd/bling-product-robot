import { useCallback, useEffect, useRef, useState } from "react";
import { Download, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { ExportJobStatus } from "@/components/ExportJobStatus";

export default function ProductExports() {
  const [choices, setChoices] = useState({ platforms: [], stores: [] });
  const [selected, setSelected] = useState(["shopee", "amazon", "kwai"]);
  const [allStores, setAllStores] = useState(false);
  const [text, setText] = useState("");
  const [limit, setLimit] = useState(5);
  const [source, setSource] = useState("all");
  const [stock, setStock] = useState(false);
  const [job, setJob] = useState(null);
  const [history, setHistory] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const selectedJob = useRef(null);
  const showError = err => setError(typeof err.response?.data?.detail === "string" ? err.response.data.detail : "Não foi possível concluir a operação.");
  const refresh = useCallback(async (id) => {
    const data = (await api.get(`/product-exports/jobs/${id}`)).data;
    if (selectedJob.current === id) setJob(data);
  }, []);
  const load = useCallback(async () => {
    try {
      const [cRes, hRes] = await Promise.allSettled([api.get("/product-exports/destinations"), api.get("/product-exports/jobs")]);
      if (cRes.status === "fulfilled") setChoices(cRes.value.data);
      if (hRes.status === "fulfilled") {
        const historyData = hRes.value.data;
        setHistory(historyData);
        if (!selectedJob.current && historyData.length) { selectedJob.current = historyData[0].id; await refresh(historyData[0].id); }
      }
      const failed = [cRes, hRes].find(r => r.status === "rejected");
      if (failed) showError(failed.reason);
    } catch (err) { showError(err); }
  }, [refresh]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!job || !["running", "pausing"].includes(job.status)) return;
    const timer = setInterval(() => refresh(job.id).catch(showError), 2000);
    return () => clearInterval(timer);
  }, [job, refresh]);
  const action = async (kind) => {
    setBusy(true); setError("");
    try {
      if (kind === "create") {
        const skus = [...new Set(text.split(/[\n,;]+/).map(s => s.trim()).filter(Boolean))];
        const { data } = await api.post("/product-exports/jobs", { destinations: selected, all_stores: allStores, skus, source, in_stock_only: stock, limit: Math.max(1, Math.min(20, Number(limit) || 5)) });
        selectedJob.current = data.id; setJob(data); await refresh(data.id); await load();
      } else { await api.post(`/product-exports/jobs/${job.id}/${kind}`); await refresh(job.id); }
    } catch (err) { showError(err); } finally { setBusy(false); }
  };
  const download = async (dest) => {
    setBusy(true); setError("");
    try {
      const response = await api.get(`/product-exports/jobs/${job.id}/files/${dest}`, { responseType: "blob" });
      const filename = response.headers["content-disposition"]?.match(/filename="([^"]+)"/)?.[1] || `${dest}_revisar.xlsx`;
      const url = URL.createObjectURL(response.data); const a = document.createElement("a"); a.href = url; a.download = filename; a.click(); URL.revokeObjectURL(url);
    } catch (err) {
      if (err.response?.data instanceof Blob) { try { setError(JSON.parse(await err.response.data.text()).detail); } catch { showError(err); } } else showError(err);
    } finally { setBusy(false); }
  };
  const toggle = id => setSelected(items => items.includes(id) ? items.filter(x => x !== id) : [...items, id]);
  return <div className="space-y-6" data-testid="product-exports-page">
    <header className="flex flex-wrap gap-3 justify-between"><div><div className="label-overline mb-2">Catálogo multiloja</div><h1 className="font-display text-3xl font-bold">Exportar produtos</h1></div>
      <Button variant="outline" data-testid="export-refresh" onClick={load} disabled={busy}><RefreshCw className="h-4 w-4 mr-2" />Atualizar lojas</Button></header>
    <p className="text-sm border-l-2 border-amber-400 pl-3" data-testid="export-publication-notice">Planilhas para revisão. Nenhum produto será publicado automaticamente. Kwai e lojas sem modelo oficial recebem arquivo de conferência.</p>
    {choices.warning && <p className="text-sm text-amber-800" data-testid="export-store-warning">{choices.warning}</p>}
    <section className="space-y-4 border-y py-5">
      <h2 className="text-base font-semibold">Destinos</h2>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">{choices.platforms.map(dest => <label key={dest.id} className="flex gap-2 items-start text-sm min-w-0">
        <input type="checkbox" data-testid={`export-destination-${dest.id}`} checked={selected.includes(dest.id)} onChange={() => toggle(dest.id)} className="mt-1" />
        <span className="min-w-0 break-words">{dest.name}<small className="block text-muted-foreground mt-1">{dest.format}</small></span></label>)}</div>
      <label className="flex gap-2 text-sm font-semibold"><input type="checkbox" data-testid="export-all-stores" checked={allStores} disabled={!choices.stores.length} onChange={e => setAllStores(e.target.checked)} />Todas as lojas Bling ({choices.stores.length})</label>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">{choices.stores.map(dest => <label key={dest.id} className="flex gap-2 text-sm min-w-0"><input type="checkbox" data-testid={`export-destination-${dest.id}`} checked={allStores || selected.includes(dest.id)} disabled={allStores} onChange={() => toggle(dest.id)} className="shrink-0" /><span className="break-words min-w-0">{dest.name}</span></label>)}</div>
    </section>
    <section className="grid gap-4 sm:grid-cols-2">
      <label className="text-sm">SKUs específicos<textarea data-testid="export-skus" rows={4} className="mt-2 w-full border p-3" value={text} onChange={e => setText(e.target.value)} placeholder="Vazio: produtos recentes do fornecedor selecionado" /></label>
      <div className="grid grid-cols-2 gap-3"><label className="text-sm">Fornecedor<select data-testid="export-source" className="mt-2 w-full border p-2" value={source} onChange={e => setSource(e.target.value)}><option value="all">Todos (inclui histórico)</option><option value="johndrop">JohnDrop</option></select></label>
        <label className="text-sm">Limite (1–20)<input type="number" min={1} max={20} data-testid="export-limit" className="mt-2 w-full border p-2" value={limit} onChange={e => setLimit(e.target.value)} /></label>
        <label className="text-sm flex gap-2 col-span-2"><input type="checkbox" data-testid="export-stock-only" checked={stock} onChange={e => setStock(e.target.checked)} />Somente com estoque confirmado</label></div>
    </section>
    <Button data-testid="export-start" disabled={busy || (!selected.length && !allStores) || ["running", "pausing"].includes(job?.status)} onClick={() => action("create")}><Download className="h-4 w-4 mr-2" />Exportar produtos</Button>
    {error && <p role="alert" className="p-3 border border-rose-200 text-rose-700 text-sm break-words" data-testid="export-error">{error}</p>}
    {history.length > 0 && <label className="block text-sm">Histórico<select className="mt-2 w-full border p-2" data-testid="export-history" value={job?.id || ""} disabled={busy} onChange={e => { selectedJob.current = e.target.value; refresh(e.target.value).catch(showError); }}>
      {history.map(h => <option key={h.id} value={h.id}>{new Date(h.created_at).toLocaleString("pt-BR")} · {h.skus.length} produtos</option>)}</select></label>}
    <ExportJobStatus job={job} busy={busy} onAction={action} onDownload={download} />
  </div>;
}