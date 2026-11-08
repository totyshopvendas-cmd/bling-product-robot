import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { AlertTriangle, Bot, CheckCircle2, Loader2, PackageSearch, Play, RefreshCw, Square, UserPlus } from "lucide-react";
import { endpoints } from "@/lib/api";
import { logger } from "@/lib/logger";
import { RobotVariationDecision } from "@/components/RobotVariationDecision";
import { DropperPhotos } from "@/components/DropperPhotos";

const POLL_MS = 2500;
const actionLabel = { would_create: "Novo cadastro previsto", would_preserve: "Já existe — preservar", needs_connection: "Bling indisponível — existência não conferida", exists: "Já existe — preservado", created: "Produto criado", partial: "Cadastro parcial — revisar", error: "Erro no cadastro" };

const stateLabel = {
  idle: "Ocioso",
  running: "Em execução",
  error: "Erro",
};

export default function DropperRobot() {
  const [status, setStatus] = useState(null);
  const [products, setProducts] = useState([]);
  const [maxProducts, setMaxProducts] = useState(5);
  const [dryRun, setDryRun] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [skuFilter, setSkuFilter] = useState("");
  const selectedSkus = () => skuFilter.split(/[\n,; ]+/).map(s => s.trim().toUpperCase()).filter(Boolean);

  const load = useCallback(async () => {
    try {
      const [{ data: s }, { data: p }] = await Promise.all([
        endpoints.dropperStatus(),
        endpoints.dropperProducts(20),
      ]);
      setStatus(s);
      setProducts(p || []);
      setLoadError("");
    } catch (err) {
      logger.error("dropper load", err);
      setLoadError("Atualização indisponível. Os dados abaixo podem estar desatualizados.");
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const parseError = (err) => {
    const detail = err?.response?.data?.detail;
    if (Array.isArray(detail)) return detail.map((d) => d?.msg || JSON.stringify(d)).join("; ");
    if (typeof detail === "object" && detail) return detail.message || JSON.stringify(detail);
    return detail || err?.message || "Falha no robô Dropper";
  };

  const safeLimit = () => {
    const n = Number(maxProducts);
    if (!Number.isFinite(n)) return 5;
    return Math.max(1, Math.min(n, 20));
  };

  const runAction = async (fn, okMessage) => {
    setBusy(true);
    try {
      const response = await fn();
      if (response?.data?.ok === false) throw new Error(response.data.message || "A operação não foi confirmada pelo fornecedor.");
      toast.success(okMessage);
      await load();
    } catch (err) {
      toast.error(parseError(err));
    } finally {
      await load();
      setBusy(false);
    }
  };

  const running = status?.state === "running";
  const credsOk = status?.credentials?.username_set && status?.credentials?.password_set;
  const chromiumOk = status?.chromium?.installed;
  const loginFailed = status?.last_login?.ok === false;
  const captureReady = status?.capture?.status === "completed" && status.capture.saved > 0;
  const historicalProducts = !captureReady || status?.last_action === "scrape" && status?.state === "error";
  const captureLabel = historicalProducts ? "Produtos salvos anteriormente" : "Produtos da última captura";
  const visibleProducts = historicalProducts ? products : products.filter(p => p.capture_run_id === status.capture.id);

  return (
    <div className="space-y-6" data-testid="dropper-page">
      <div>
        <div className="label-overline mb-1">Novo fornecedor</div>
        <h1 className="font-display text-3xl font-bold tracking-tighter">Robô Dropper</h1>
        <p className="text-sm text-muted-foreground mt-1 max-w-3xl">
          Cadastro e recuperação no Bling · fotos, descrição, ficha técnica, fornecedor e estoque confirmado.
        </p>
      </div>

      {loadError && <p role="alert" className="border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800" data-testid="dropper-load-error">{loadError}</p>}
      <section className="grid grid-cols-1 md:grid-cols-3 gap-3" data-testid="dropper-status-grid">
        <StatusCard testid="dropper-credentials-status" label="Acesso Dropper" ok={credsOk && !loginFailed} text={loginFailed ? "Acesso não confirmado" : status?.last_login?.ok ? "Último login confirmado" : credsOk ? "Credenciais salvas — validar" : "Credenciais pendentes"} />
        <StatusCard testid="dropper-chromium-status" label="Navegador" ok={chromiumOk} text={chromiumOk ? "Pronto" : "Instalando/indisponível"} />
        <StatusCard testid="dropper-state-status" label="Estado" ok={status?.state !== "error"} text={stateLabel[status?.state] || "—"} pulse={running} />
      </section>

      <section className="border border-border bg-white p-5 space-y-4" data-testid="dropper-controls-card">
        <div className="grid gap-4 lg:grid-cols-[1fr_220px]">
          <div className="bg-zinc-50 border border-border p-4 min-h-[86px]">
            <div className="label-overline mb-1">Acontecendo agora</div>
            <div className="text-sm font-mono break-words" data-testid="dropper-current-action">
              {status?.current || status?.message || "Aguardando comando"}
            </div>
          </div>
          <label className="block">
            <span className="label-overline">Limite inicial</span>
            <input
              data-testid="dropper-limit-input"
              type="number"
              min="1"
              max="20"
              value={maxProducts}
                onChange={(e) => setMaxProducts(e.target.value)}
              className="mt-2 w-full border border-border px-3 py-2 text-sm outline-none focus:border-[#EE7B22]"
            />
          </label>
        </div>

        <label className="block text-sm">SKUs para cadastrar ou corrigir
          <input data-testid="dropper-sku-filter" className="mt-2 w-full border border-border px-3 py-2" value={skuFilter} onChange={e => setSkuFilter(e.target.value)} placeholder="Ex.: PRODDP2404 · vazio usa o limite acima" disabled={busy || running} />
        </label>

        <label className="flex items-start gap-2 text-sm border border-amber-200 bg-amber-50 p-3" data-testid="dropper-dry-run-row">
          <input
            data-testid="dropper-dry-run-toggle"
            type="checkbox"
            checked={dryRun}
            onChange={(e) => setDryRun(e.target.checked)}
            className="mt-0.5"
          />
          <span>
            <strong>{dryRun ? "Prévia — sem gravação no Bling" : "Modo real"}</strong>: {dryRun ? "consulta novamente o fornecedor e mostra os dados e pendências" : "cria ou corrige os SKUs selecionados, incluindo fotos e saldos confirmados"}.
          </span>
        </label>

        <div className="flex flex-wrap gap-2">
          <ActionButton testid="dropper-login-test-button" disabled={busy || running} icon={CheckCircle2} onClick={() => runAction(endpoints.dropperLoginTest, "Login Dropper validado")}>
            Testar login
          </ActionButton>
          <ActionButton testid="dropper-scrape-button" disabled={busy || running} icon={PackageSearch} onClick={() => runAction(() => endpoints.dropperScrapeStart(safeLimit()), "Leitura Dropper iniciada")}>
            Capturar {safeLimit()} {safeLimit() === 1 ? "produto" : "produtos"}
          </ActionButton>
          <ActionButton testid="dropper-supplier-button" disabled={busy || running} icon={UserPlus} onClick={() => runAction(endpoints.dropperSupplierEnsure, "Fornecedor Dropper conferido no Bling")}>
            Criar fornecedor
          </ActionButton>
          <ActionButton testid="dropper-import-button" disabled={busy || running || loginFailed || !captureReady && selectedSkus().length === 0} icon={Play} primary onClick={() => runAction(() => endpoints.dropperImportStart(safeLimit(), dryRun, selectedSkus()), dryRun ? "Prévia completa iniciada" : "Cadastro completo iniciado")}>
            {dryRun ? "Prévia completa" : "Cadastrar e completar"}
          </ActionButton>
          <ActionButton testid="dropper-repair-button" disabled={busy || running || loginFailed} icon={PackageSearch} onClick={() => runAction(() => endpoints.dropperImportStart(safeLimit(), dryRun, selectedSkus(), true), dryRun ? "Prévia de correção iniciada" : "Correção dos cadastrados iniciada")}>
            {dryRun ? "Conferir cadastrados" : "Corrigir cadastrados"}
          </ActionButton>
          <ActionButton testid="dropper-stop-button" disabled={!running} icon={Square} onClick={() => runAction(endpoints.dropperStop, "Parada solicitada")}>
            Parar
          </ActionButton>
          <ActionButton testid="dropper-refresh-button" disabled={busy} icon={RefreshCw} onClick={load}>
            Atualizar
          </ActionButton>
        </div>
      </section>

      <section className="grid grid-cols-3 border border-border bg-white divide-x divide-border" data-testid="dropper-metrics-card">
        <Metric testid="dropper-processed-count" label="Processados" value={status?.processed || 0} />
        <Metric testid="dropper-success-count" label={status?.last_action === "import_dry_run" ? "Análises" : "Conferidos"} value={status?.success || 0} tone="emerald" />
        <Metric testid="dropper-failed-count" label="Falhas" value={status?.failed || 0} tone="rose" />
      </section>

      {status?.message && status.state === "error" && (
        <div className="border border-rose-200 bg-rose-50 text-rose-800 p-4 text-sm flex gap-2" data-testid="dropper-error-alert">
          <AlertTriangle className="h-4 w-4 mt-0.5 flex-shrink-0" />
          <span>{status.message}</span>
        </div>
      )}
      {loginFailed && status?.state !== "error" && <div role="alert" className="border border-rose-200 bg-rose-50 text-rose-800 p-4 text-sm" data-testid="dropper-login-error">{status.last_login.message}</div>}
      {historicalProducts && products.length > 0 && <div role="status" className="border border-amber-200 bg-amber-50 text-amber-900 p-4 text-sm" data-testid="dropper-history-notice">
        Nenhuma captura atual confirmada. Os produtos abaixo são do histórico e não serão usados automaticamente no cadastro.
      </div>}

      {status?.last_preview?.length > 0 && (
        <section className="border border-border bg-white" data-testid="dropper-preview-card">
          <div className="px-4 py-3 border-b border-border font-semibold text-sm" data-testid="dropper-results-heading">{status.historical_result ? "Última execução registrada" : "Resultado da execução"}
            {status.historical_result && <p className="font-normal text-xs text-muted-foreground mt-1" data-testid="dropper-historical-date">{new Date(status.result_updated_at).toLocaleString("pt-BR")} · Não representa uma nova conferência.</p>}
          </div>
          <div className="divide-y divide-border">
            {status.last_preview.map((item) => (
              <div key={item.sku} className="p-4 text-sm" data-testid={`dropper-preview-${item.sku}`}>
                <div className="flex flex-wrap gap-2 items-center">
                  <span className="font-mono font-semibold">{item.sku}</span>
                  <span className="text-zinc-600" data-testid={`dropper-preview-action-${item.sku}`}>{({ would_repair: "Correção prevista", repaired: "Cadastro conferido e corrigido", ...actionLabel })[item.action] || item.action}</span>
                  {item.payload?.marca ? <span className="text-zinc-600">Marca {item.payload.marca}</span> : null}
                  {item.payload?.preco ? <span className="text-zinc-600">R$ {Number(item.payload.preco).toFixed(2).replace('.', ',')}</span> : null}
                </div>
                {item.payload?.nome ? <div className="mt-1 break-words">{item.payload.nome}</div> : null}
                <DropperPhotos urls={item.payload?.midia?.imagens?.imagensURL?.map(image => image.link) || item.image_urls || []} name={item.payload?.nome || item.sku} testId={`dropper-preview-photos-${item.sku}`} />
                <RobotVariationDecision plan={item.variation_plan} testId={`dropper-preview-variations-${item.sku}`} />
                <div className="mt-2 text-xs" data-testid={`dropper-completeness-${item.sku}`}>Fotos: {item.photos ?? "—"} · Conteúdo: {item.content_mode === "ai" ? "IA" : "Fornecedor reformatado"} · Saldos conferidos: {item.stocks?.length ?? "—"}</div>
                {item.facts && <div className="mt-2 text-xs break-words" data-testid={`dropper-facts-${item.sku}`}>Marca: {item.facts.brand || "Não informada"} · NCM: {item.facts.ncm || "Não informado"} · EAN: {item.facts.gtin || "Não informado"} · Estoque na fonte: {item.stock ?? "Não informado"}</div>}
                {item.issues?.length > 0 && <ul className="mt-2 pl-4 list-disc text-xs text-amber-800 space-y-1" data-testid={`dropper-issues-${item.sku}`}>{item.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul>}
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="border border-border bg-white" data-testid="dropper-products-card">
        <div className="px-4 py-3 border-b border-border flex items-center gap-2">
          <Bot className="h-4 w-4 text-[#EE7B22]" />
          <span className="font-semibold text-sm" data-testid="dropper-products-heading">{captureLabel}</span>
        </div>
        {visibleProducts.length === 0 ? (
          <div className="p-6 text-sm text-muted-foreground" data-testid="dropper-empty-products">Nenhum produto capturado ainda.</div>
        ) : (
          <div className="divide-y divide-border">
            {visibleProducts.map((p) => (
              <div key={p.sku} className="p-4 text-sm" data-testid={`dropper-product-${p.sku}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono font-semibold">{p.sku}</span>
                  <span className="text-zinc-500" data-testid={`dropper-source-stock-${p.sku}`}>Estoque {p.stock ?? "não informado"}</span>
                  {p.cost ? <span className="text-zinc-500">Custo R$ {Number(p.cost).toFixed(2).replace('.', ',')}</span> : null}
                  {p.variations?.length ? <span className="text-emerald-700 bg-emerald-50 border border-emerald-200 px-2 py-0.5">{p.variations.length} variações</span> : null}
                </div>
                <div className="mt-1 font-medium break-words">{p.raw_title}</div>
                <div className="mt-1 text-xs text-zinc-500" data-testid={`dropper-product-provenance-${p.sku}`}>
                  {captureReady && p.capture_run_id === status.capture.id ? "Capturado nesta leitura" : "Histórico — fora da última captura"}
                  {p.captured_at ? ` · ${new Date(p.captured_at).toLocaleString("pt-BR")}` : ""}
                </div>
                <DropperPhotos urls={p.images} name={p.raw_title || p.sku} testId={`dropper-source-photos-${p.sku}`} />
                <div className="mt-1 text-xs text-zinc-500 line-clamp-2">{p.raw_description}</div>
                <RobotVariationDecision plan={p.variation_plan} testId={`dropper-product-variations-${p.sku}`} />
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

function StatusCard({ label, ok, text, pulse, testid }) {
  return (
    <div className={`border p-4 bg-white ${ok ? "border-emerald-200" : "border-amber-200"}`} data-testid={testid}>
      <div className="label-overline mb-1">{label}</div>
      <div className="flex items-center gap-2 text-sm font-semibold">
        <span className={`h-2.5 w-2.5 rounded-full ${ok ? "bg-emerald-500" : "bg-amber-500"} ${pulse ? "status-pulse" : ""}`} />
        {text}
      </div>
    </div>
  );
}

function Metric({ label, value, tone = "zinc", testid }) {
  const color = tone === "emerald" ? "text-emerald-600" : tone === "rose" ? "text-rose-600" : "text-zinc-900";
  return (
    <div className="p-4" data-testid={testid}>
      <div className="label-overline">{label}</div>
      <div className={`font-display text-2xl font-bold ${color}`}>{value}</div>
    </div>
  );
}

function ActionButton({ children, icon: Icon, primary, disabled, onClick, testid }) {
  const [pending, setPending] = useState(false);
  const handleClick = async () => {
    setPending(true);
    try { await onClick(); } finally { setPending(false); }
  };
  return (
    <button
      data-testid={testid}
      disabled={disabled}
      aria-busy={pending}
      onClick={handleClick}
      className={`inline-flex items-center gap-2 px-4 py-2 text-sm font-medium border disabled:opacity-50 transition-colors ${
        primary ? "bg-[#EE7B22] border-[#EE7B22] text-white hover:bg-[#d96d1c]" : "bg-white border-border hover:bg-zinc-50"
      }`}
    >
      {pending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Icon className="h-4 w-4" />}
      {children}
    </button>
  );
}