import { useRef, useState } from "react";
import { toast } from "sonner";
import { CheckCircle2, Loader2, SlidersHorizontal, XCircle } from "lucide-react";
import { endpoints } from "@/lib/api";
import { logger } from "@/lib/logger";

const EXAMPLE = `Disponível nas cores:
- Roxo (08 und)
- Pink (03 und)
- Azul (02 und)
- Amarelo (esgotado)

Tamanho único.
Medidas do produto: 20x30x10 cm.`;

export default function VariationAnalyzer() {
  const [description, setDescription] = useState(EXAMPLE);
  const [title, setTitle] = useState("");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const versionRef = useRef(0);

  const analyze = async () => {
    setLoading(true);
    setError("");
    setResult(null);
    const requestVersion = ++versionRef.current;
    try {
      const { data } = await endpoints.variationsAnalyze({ title, description });
      if (versionRef.current === requestVersion) {
        setResult(data);
      }
    } catch (err) {
      logger.error("variation analyze", err);
      const message = err?.response?.data?.detail || "Falha ao analisar variações";
      if (versionRef.current === requestVersion) {
        setError(typeof message === "string" ? message : "Falha ao analisar variações");
        toast.error("Falha ao analisar");
      }
    } finally {
      if (versionRef.current === requestVersion) {
        setLoading(false);
      }
    }
  };

  const updateTitle = (value) => {
    versionRef.current += 1;
    setTitle(value);
    setResult(null);
    setError("");
    setLoading(false);
  };

  const updateDescription = (value) => {
    versionRef.current += 1;
    setDescription(value);
    setResult(null);
    setError("");
    setLoading(false);
  };

  return (
    <div className="space-y-6" data-testid="variation-analyzer-page">
      <div>
        <div className="label-overline mb-1">Regras dos fornecedores</div>
        <h1 className="font-display text-3xl font-bold tracking-tighter">Detector de Variações</h1>
        <p className="text-sm text-muted-foreground mt-1 max-w-3xl">
          Cole uma descrição para ver se o robô criaria variações por Cor, Tamanho, Modelo ou Medida. Esta tela só analisa; não cadastra produto.
        </p>
      </div>

      <section className="border border-border bg-white p-5 space-y-4" data-testid="variation-input-card">
        <label className="block">
          <span className="label-overline">Título opcional</span>
          <input
            data-testid="variation-title-input"
            value={title}
            onChange={(e) => updateTitle(e.target.value)}
            className="mt-2 w-full border border-border px-3 py-2 text-sm outline-none focus:border-[#EE7B22]"
            placeholder="Ex.: Garrafa térmica squeeze 600 ml"
          />
        </label>
        <label className="block">
          <span className="label-overline">Descrição do fornecedor</span>
          <textarea
            data-testid="variation-description-input"
            value={description}
            onChange={(e) => updateDescription(e.target.value)}
            rows={10}
            className="mt-2 w-full border border-border px-3 py-2 text-sm outline-none focus:border-[#EE7B22] font-mono"
          />
        </label>
        <div className="flex flex-wrap gap-2">
          <button
            data-testid="variation-analyze-button"
            onClick={analyze}
            disabled={loading || !description.trim()}
            className="inline-flex items-center gap-2 bg-[#EE7B22] hover:bg-[#d96d1c] text-white px-4 py-2 text-sm font-medium disabled:opacity-50 transition-colors"
          >
            {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <SlidersHorizontal className="h-4 w-4" />}
            Analisar variações
          </button>
        </div>
      </section>

      {error ? (
        <div className="border border-rose-200 bg-rose-50 text-rose-800 p-3 text-sm" data-testid="variation-error-alert">
          {error}
        </div>
      ) : null}

      {result && (
        <section className="border border-border bg-white" data-testid="variation-result-card">
          <div className="p-4 border-b border-border">
            <div className="label-overline mb-1">Resultado</div>
            <div className="font-semibold" data-testid="variation-summary">{result.summary}</div>
          </div>
          <div className="grid md:grid-cols-2 gap-0 divide-y md:divide-y-0 md:divide-x divide-border">
            {result.axes.map((axis) => (
              <AxisCard key={axis.axis} axis={axis} />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

function AxisCard({ axis }) {
  return (
    <div className="p-4 space-y-3" data-testid={`variation-axis-${axis.axis.toLowerCase()}`}>
      <div className="flex items-center justify-between gap-3">
        <div className="font-display text-xl font-semibold">{axis.axis}</div>
        <span className={`inline-flex items-center gap-1 text-xs border px-2 py-1 ${axis.should_create ? "bg-emerald-50 text-emerald-700 border-emerald-200" : "bg-zinc-50 text-zinc-600 border-border"}`}>
          {axis.should_create ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
          {axis.should_create ? "Criar" : "Não criar"}
        </span>
      </div>
      <p className="text-sm text-zinc-700" data-testid={`variation-axis-reason-${axis.axis.toLowerCase()}`}>{axis.decision_reason}</p>
      {axis.blocked ? <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 p-2">Bloqueio: {axis.block_reason}</div> : null}
      {axis.options.length > 0 && (
        <div className="space-y-2" data-testid={`variation-axis-options-${axis.axis.toLowerCase()}`}>
          {axis.options.map((opt) => (
            <div key={opt.value} className="flex items-center justify-between gap-2 border border-border px-3 py-2 text-sm">
              <span className="font-medium" data-testid={`variation-option-${axis.axis.toLowerCase()}-${opt.value.toLowerCase().replace(/\s+/g, '-')}`}>{opt.value}</span>
              <span className="text-xs text-zinc-500" data-testid={`variation-option-stock-${axis.axis.toLowerCase()}-${opt.value.toLowerCase().replace(/\s+/g, '-')}`}>{opt.stock_status === "unknown" ? "sem qtd." : opt.stock_status === "out_of_stock" ? "estoque 0" : `${opt.stock} un`}</span>
            </div>
          ))}
        </div>
      )}
      {axis.ignored.length > 0 && (
        <details className="text-xs text-zinc-500" data-testid={`variation-axis-ignored-${axis.axis.toLowerCase()}`}>
          <summary>Ignorados ({axis.ignored.length})</summary>
          <ul className="mt-2 list-disc pl-4 space-y-1">
            {axis.ignored.slice(0, 8).map((item) => <li key={item}>{item}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}