import { useState } from "react";
import { Download, Search, ListChecks } from "lucide-react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";

const show = (value) => value === null || value === undefined || value === "" ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value);

export default function ExportAudit() {
  const [text, setText] = useState("");
  const [marketplace, setMarketplace] = useState("shopee");
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const skus = [...new Set(text.split(/[\n,;]+/).map(s => s.trim()).filter(Boolean))];
  const run = async (sample = false) => {
    setBusy(true); setError(""); setReport(null);
    try {
      if (sample) setText((await api.get("/export-audit/sample-skus")).data.skus.join("\n"));
      else setReport((await api.post("/export-audit/report", { skus, marketplace })).data);
    } catch (err) { setError(typeof err.response?.data?.detail === "string" ? err.response.data.detail : "Não foi possível gerar o relatório."); }
    finally { setBusy(false); }
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
    const a = document.createElement("a"); a.href = url; a.download = "auditoria-exportacao.json"; a.click(); URL.revokeObjectURL(url);
  };
  return <div className="space-y-6" data-testid="export-audit-page">
    <header><div className="label-overline mb-2">Conferência fiscal</div><h1 className="font-display text-3xl font-bold">Auditoria da exportação</h1>
      <p className="mt-2 text-sm text-muted-foreground" data-testid="export-audit-read-only">Somente leitura · Nenhuma correção será aplicada no Bling.</p></header>
    <section className="space-y-4 border-y border-border py-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="text-sm">3 SKUs reais<textarea aria-label="3 SKUs reais" data-testid="export-audit-skus" className="mt-2 w-full border p-3" rows={3} value={text} disabled={busy} onChange={e => { setText(e.target.value); setReport(null); }} /></label>
        <label className="text-sm">Planilha<select data-testid="export-audit-marketplace" className="mt-2 block w-full border p-3" value={marketplace} disabled={busy} onChange={e => { setMarketplace(e.target.value); setReport(null); }}>
          <option value="shopee">Shopee</option><option value="amazon">Amazon</option><option value="magalu">Magazine Luiza</option></select></label>
      </div>
      <div className="flex flex-wrap gap-2"><Button variant="outline" data-testid="export-audit-sample" disabled={busy} onClick={() => run(true)}><ListChecks className="h-4 w-4 mr-2" />Usar 3 SKUs recentes</Button>
        <Button data-testid="export-audit-run" disabled={busy || skus.length !== 3} onClick={() => run()}><Search className="h-4 w-4 mr-2" />{busy ? "Consultando…" : "Comparar campos"}</Button>
        {report && <Button variant="outline" data-testid="export-audit-download" onClick={download}><Download className="h-4 w-4 mr-2" />Baixar relatório</Button>}</div>
    </section>
    {error && <p role="alert" className="text-rose-700" data-testid="export-audit-error">{error}</p>}
    {report && <>
      <p className={`p-3 border text-sm ${report.complete_live_comparison ? "border-emerald-200 bg-emerald-50" : "border-amber-200 bg-amber-50"}`} data-testid="export-audit-live-status">
        {report.complete_live_comparison ? "3 SKUs consultados no Bling atual." : "Comparação incompleta: não foi possível consultar todos os detalhes no Bling atual."}</p>
      <section><h2 className="font-semibold text-base">Achados no código atual</h2><ul className="mt-3 space-y-2 text-sm list-disc pl-5">{report.findings.map((f, i) => <li key={i} data-testid={`export-audit-finding-${i}`}>{f}</li>)}</ul></section>
      {report.products.map((product, i) => <section key={product.sku} className="border-t pt-5 min-w-0" data-testid={`export-audit-product-${i}`}>
        <h2 className="font-mono font-semibold break-all">{product.sku}</h2><p className="text-xs mt-1 text-muted-foreground" data-testid={`export-audit-source-${i}`}>{product.sheet_source}</p>
        {product.error && <p className="text-amber-800 text-sm mt-2 break-words" data-testid={`export-audit-product-error-${i}`}>{product.error}</p>}
        {product.rows.map((row, j) => <details key={`${row.sku}-${j}`} className="mt-4" open={j === 0} data-testid={`export-audit-row-${i}-${j}`}>
          <summary className="text-sm font-semibold cursor-pointer break-all" data-testid={`export-audit-row-toggle-${i}-${j}`}>{row.sku}</summary>
          <div className="mt-3 divide-y border-y">{row.fields.map((field, k) => <div key={field.field} className="grid grid-cols-1 lg:grid-cols-4 gap-2 py-3 text-sm min-w-0" data-testid={`export-audit-field-${i}-${j}-${k}`}>
            <div className="min-w-0 break-words"><strong>{field.field}</strong><div className="text-xs text-muted-foreground">{field.path}</div></div>
            <div className="min-w-0 break-all"><span className="label-overline block">Lista</span>{show(field.list_value)}</div>
            <div className="min-w-0 break-all"><span className="label-overline block">Detalhe</span>{show(field.detail_value)}<p className="text-xs text-muted-foreground mt-1">{field.detail_origin}</p></div>
            <div className="min-w-0 break-all"><span className="label-overline block">Planilha · {field.sheet_column || "Sem coluna"}</span>{show(field.sheet_value)}<p className="text-xs text-muted-foreground mt-1">{field.status}</p></div>
          </div>)}</div>
        </details>)}
      </section>)}
    </>}
  </div>;
}