import { useState } from "react";
import { toast } from "sonner";
import { Download, FileSpreadsheet, Loader2, Sparkles, AlertTriangle, CheckCircle2 } from "lucide-react";
import { endpoints } from "@/lib/api";
import { logger } from "@/lib/logger";

const DEFAULT_LIMIT = 5;

const MARKETPLACES = [
  { id: "magalu", label: "Magazine Luiza", file: "XLSX" },
  { id: "shopee", label: "Shopee", file: "XLSX" },
  { id: "amazon", label: "Amazon", file: "XLSM" },
];

function parseSkus(text) {
  return text
    .split(/[\n,;]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function downloadBlob(blob, filename) {
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
}

export default function MagaluExportPage() {
  const [limit, setLimit] = useState(DEFAULT_LIMIT);
  const [marketplace, setMarketplace] = useState("magalu");
  const [skuText, setSkuText] = useState("");
  const [useAi, setUseAi] = useState(true);
  const [includeVariations, setIncludeVariations] = useState(true);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [preview, setPreview] = useState(null);

  const payload = () => ({
    limit: Math.max(1, Math.min(Number(limit) || DEFAULT_LIMIT, 20)),
    marketplace,
    skus: parseSkus(skuText),
    use_ai: useAi,
    include_variations: includeVariations,
  });

  const generatePreview = async () => {
    setLoadingPreview(true);
    try {
      const { data } = await endpoints.magaluPreview(payload());
      setPreview(data);
      toast.success(`${data.products} produto(s), ${data.rows} linha(s) preparadas`);
    } catch (err) {
      logger.error("magalu preview:", err);
      toast.error(err?.response?.data?.detail || "Falha ao gerar prévia Magalu");
    } finally {
      setLoadingPreview(false);
    }
  };

  const exportSheet = async () => {
    setDownloading(true);
    try {
      const { data } = await endpoints.magaluExport(payload());
      const ext = marketplace === "amazon" ? "xlsm" : "xlsx";
      downloadBlob(data, `${marketplace}_produtos_${new Date().toISOString().slice(0, 10)}.${ext}`);
      toast.success("Planilha gerada para download");
      await generatePreview();
    } catch (err) {
      logger.error("magalu export:", err);
      toast.error(err?.response?.data?.detail || "Falha ao baixar planilha Magalu");
    } finally {
      setDownloading(false);
    }
  };

  const rows = preview?.preview_rows || [];
  const warnings = (preview?.groups || []).reduce((n, g) => n + (g.warnings?.length || 0), 0);

  return (
    <div className="space-y-6" data-testid="magalu-export-page">
      <div className="flex flex-col lg:flex-row lg:items-start lg:justify-between gap-4">
        <div>
          <div className="label-overline mb-1">Marketplaces</div>
          <h1 className="font-display text-3xl font-bold tracking-tighter">Planilhas de Cadastro</h1>
          <p className="text-sm text-muted-foreground mt-1 max-w-3xl">
            Gera arquivos oficiais para Magalu, Shopee e Amazon usando Bling + JohnDrop. O robô preenche
            produto, variações, preço, estoque, dimensões, imagens, dados fiscais seguros e sinaliza o que precisa revisão.
          </p>
        </div>
      </div>

      <section className="border border-border bg-white p-5" data-testid="magalu-controls-card">
        <div className="mb-4">
          <span className="label-overline">Marketplace</span>
          <div className="mt-2 grid grid-cols-1 sm:grid-cols-3 gap-2" data-testid="marketplace-picker">
            {MARKETPLACES.map((m) => (
              <button
                key={m.id}
                data-testid={`marketplace-option-${m.id}`}
                onClick={() => { setMarketplace(m.id); setPreview(null); }}
                className={`text-left border px-3 py-2 transition-colors ${marketplace === m.id ? "border-[#EE7B22] bg-orange-50" : "border-border hover:bg-zinc-50"}`}
              >
                <div className="text-sm font-semibold">{m.label}</div>
                <div className="text-xs text-muted-foreground">Modelo {m.file}</div>
              </button>
            ))}
          </div>
        </div>
        <div className="grid gap-4 lg:grid-cols-[1fr_220px]">
          <label className="block">
            <span className="label-overline">SKUs específicos</span>
            <textarea
              data-testid="magalu-skus-input"
              value={skuText}
              onChange={(e) => setSkuText(e.target.value)}
              rows={4}
              placeholder="Opcional: cole SKUs separados por vírgula ou linha. Se deixar vazio, uso os mais recentes."
              className="mt-2 w-full border border-border bg-white px-3 py-2 text-sm outline-none focus:border-[#EE7B22]"
            />
          </label>

          <div className="space-y-3">
            <label className="block">
              <span className="label-overline">Quantidade inicial</span>
              <input
                data-testid="magalu-limit-input"
                type="number"
                min="1"
                max="20"
                value={limit}
                onChange={(e) => setLimit(e.target.value)}
                className="mt-2 w-full border border-border px-3 py-2 text-sm outline-none focus:border-[#EE7B22]"
              />
            </label>
            <label className="flex items-center gap-2 text-sm" data-testid="magalu-ai-toggle-row">
              <input
                data-testid="magalu-ai-toggle"
                type="checkbox"
                checked={useAi}
                onChange={(e) => setUseAi(e.target.checked)}
              />
              Usar IA para ficha e texto faltante
            </label>
            <label className="flex items-center gap-2 text-sm" data-testid="magalu-variations-toggle-row">
              <input
                data-testid="magalu-variations-toggle"
                type="checkbox"
                checked={includeVariations}
                onChange={(e) => setIncludeVariations(e.target.checked)}
              />
              Exportar variações em linhas separadas
            </label>
          </div>
        </div>

        <div className="flex flex-wrap gap-3 mt-4">
          <button
            data-testid="magalu-preview-button"
            onClick={generatePreview}
            disabled={loadingPreview || downloading}
            className="inline-flex items-center gap-2 bg-zinc-900 text-white px-4 py-2 rounded-sm text-sm font-medium disabled:opacity-50 hover:bg-zinc-800 transition-colors"
          >
            {loadingPreview ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            Gerar prévia
          </button>
          <button
            data-testid="magalu-download-button"
            onClick={exportSheet}
            disabled={downloading || loadingPreview}
            className="inline-flex items-center gap-2 bg-[#EE7B22] hover:bg-[#d96d1c] text-white px-4 py-2 rounded-sm text-sm font-medium disabled:opacity-50 transition-colors"
          >
            {downloading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
            Baixar planilha pronta
          </button>
        </div>
      </section>

      {preview && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <Metric testid="magalu-products-count" label="Produtos" value={preview.products} />
          <Metric testid="magalu-rows-count" label="Linhas na planilha" value={preview.rows} />
          <Metric testid="magalu-warnings-count" label="Pontos para revisar" value={warnings} tone={warnings ? "amber" : "emerald"} />
            <Metric testid="magalu-ai-status" label="IA" value={useAi ? "ligada" : "desligada"} />
        </div>
      )}

      {preview?.groups?.length > 0 && (
        <section className="border border-border bg-white" data-testid="magalu-groups-card">
          <div className="px-4 py-3 border-b border-border flex items-center gap-2">
            <FileSpreadsheet className="h-4 w-4 text-[#EE7B22]" />
            <span className="font-medium text-sm">Resumo por produto</span>
          </div>
          <div className="divide-y divide-border">
            {preview.groups.map((g) => (
              <div key={g.sku} className="p-4 text-sm" data-testid={`magalu-group-${g.sku}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono font-semibold">{g.sku}</span>
                  <span className="text-zinc-500">{MARKETPLACES.find((m) => m.id === marketplace)?.label}</span>
                  <span className="text-zinc-500">{g.rows_count} linha(s)</span>
                  {g.warnings?.length ? (
                    <span className="inline-flex items-center gap-1 text-amber-700 bg-amber-50 px-2 py-0.5 border border-amber-200">
                      <AlertTriangle className="h-3 w-3" /> revisar
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 text-emerald-700 bg-emerald-50 px-2 py-0.5 border border-emerald-200">
                      <CheckCircle2 className="h-3 w-3" /> pronto
                    </span>
                  )}
                </div>
                {g.warnings?.length > 0 && (
                  <ul className="mt-2 list-disc pl-5 text-xs text-amber-800 space-y-1 break-words" data-testid={`magalu-warnings-${g.sku}`}>
                    {g.warnings.map((w) => <li key={w}>{w}</li>)}
                  </ul>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {rows.length > 0 && (
        <section className="border border-border bg-white" data-testid="magalu-preview-table-card">
          <div className="md:hidden divide-y divide-border" data-testid="magalu-preview-mobile-list">
            {rows.map((r, i) => (
              <div key={`${r.SKU}-mobile-${i}`} className="p-4 space-y-2 text-sm" data-testid={`magalu-preview-mobile-row-${i}`}>
                <div className="flex items-start justify-between gap-3">
                  <div className="font-mono font-semibold break-all">{r.SKU}</div>
                  <div className="text-right font-medium whitespace-nowrap">{r.ESTOQUE ?? "—"} un</div>
                </div>
                <div className="font-medium leading-snug break-words">{r.TITULO_PRODUTO}</div>
                <div className="text-xs text-zinc-600">
                  {r.Atributo_variacao_1 === "PRODUTO SEM VARIAÇÃO" ? "Sem variação" : `${r.Atributo_variacao_1}: ${r.Valor_variacao_1}`}
                </div>
                <div className="flex flex-wrap gap-2 text-xs text-zinc-500">
                  <span>Preço {r["PREÇO POR"] ? `R$ ${Number(r["PREÇO POR"]).toFixed(2).replace(".", ",")}` : "—"}</span>
                  <span>NCM {r.NCM || "—"}</span>
                  <span>Imagem {r.IMAGEM_1 ? "ok" : "—"}</span>
                </div>
              </div>
            ))}
          </div>
          <div className="hidden md:block overflow-x-auto">
            <table data-testid="magalu-preview-table" className="w-full text-sm">
              <thead className="bg-zinc-50 text-xs text-zinc-600">
                <tr>
                  <th className="px-3 py-2 text-left">SKU</th>
                  <th className="px-3 py-2 text-left">Título</th>
                  <th className="px-3 py-2 text-left">Variação</th>
                  <th className="px-3 py-2 text-right">Estoque</th>
                  <th className="px-3 py-2 text-right">Preço</th>
                  <th className="px-3 py-2 text-left">NCM</th>
                  <th className="px-3 py-2 text-left">Imagem</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {rows.map((r, i) => (
                  <tr key={`${r.SKU}-${i}`} data-testid={`magalu-preview-row-${i}`}>
                    <td className="px-3 py-2 font-mono">{r.SKU}</td>
                    <td className="px-3 py-2 min-w-[260px]">{r.TITULO_PRODUTO}</td>
                    <td className="px-3 py-2">{r.Atributo_variacao_1 === "PRODUTO SEM VARIAÇÃO" ? "Sem variação" : `${r.Atributo_variacao_1}: ${r.Valor_variacao_1}`}</td>
                    <td className="px-3 py-2 text-right">{r.ESTOQUE ?? "—"}</td>
                    <td className="px-3 py-2 text-right">{r["PREÇO POR"] ? `R$ ${Number(r["PREÇO POR"]).toFixed(2).replace(".", ",")}` : "—"}</td>
                    <td className="px-3 py-2">{r.NCM || "—"}</td>
                    <td className="px-3 py-2">{r.IMAGEM_1 ? "ok" : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

function Metric({ label, value, tone = "zinc", testid }) {
  const styles = {
    zinc: "border-border bg-white text-zinc-900",
    emerald: "border-emerald-200 bg-emerald-50 text-emerald-900",
    amber: "border-amber-200 bg-amber-50 text-amber-900",
  };
  return (
    <div className={`border p-4 ${styles[tone] || styles.zinc}`} data-testid={testid}>
      <div className="label-overline mb-1">{label}</div>
      <div className="text-2xl font-display font-semibold">{value}</div>
    </div>
  );
}