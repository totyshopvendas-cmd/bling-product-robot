import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  ImageOff, Search, Play, Square, ShieldCheck, Trash2, Calendar,
  Loader2, CheckCircle2, AlertTriangle, RefreshCw, Eye, Layers, Plug, KeyRound,
} from "lucide-react";
import { api } from "@/lib/api";
import { logger } from "@/lib/logger";

const POLL_MS = 3000;

export default function ImageCleanerPage() {
  // Step 1: Read-only scan config
  const [scope, setScope] = useState("variations");
  const [skuFilter, setSkuFilter] = useState("");
  const [maxProducts, setMaxProducts] = useState(200);
  const [resultsView, setResultsView] = useState("duplicates"); // "duplicates" | "missing"

  // Live state
  const [scanState, setScanState] = useState(null);
  const [cleanupState, setCleanupState] = useState(null);
  const [latestScan, setLatestScan] = useState(null);
  const [blingApiConnected, setBlingApiConnected] = useState(null);
  const [results, setResults] = useState([]);
  const [resultsMeta, setResultsMeta] = useState(null);
  const [searchResults, setSearchResults] = useState("");
  const [selectedProducts, setSelectedProducts] = useState(new Set());

  // Step 2: Cleanup controls
  const [tab, setTab] = useState("surgical"); // "surgical" | "period"
  const [blingUser, setBlingUser] = useState("");
  const [blingPass, setBlingPass] = useState("");
  const [maxDeletes, setMaxDeletes] = useState(300);
  const [startDate, setStartDate] = useState("01/06/2025");
  const [endDate, setEndDate] = useState("31/10/2026");
  const [maxPages, setMaxPages] = useState(20);
  const [confirmRealDelete, setConfirmRealDelete] = useState(null); // null | "surgical" | "period"
  const [testingLogin, setTestingLogin] = useState(false);
  const [loginTestResult, setLoginTestResult] = useState(null); // { ok, message?, error?, files_count? }

  const pollRef = useRef(null);
  const lastScanIdRef = useRef(null);

  const loadResults = useCallback(async (scanId, q = "", viewMode = resultsView) => {
    try {
      const params = { limit: 150, only_missing_photos: viewMode === "missing" };
      if (scanId) params.scan_id = scanId;
      if (q) params.search = q;
      const { data } = await api.get("/bling/image-cleaner/results", { params });
      setResults(data?.items || []);
      setResultsMeta(data || null);
    } catch (err) {
      logger.error("image-cleaner results:", err);
    }
  }, [resultsView]);

  const loadStatus = useCallback(async () => {
    try {
      const { data } = await api.get("/bling/image-cleaner/status");
      setScanState(data?.scan || null);
      setCleanupState(data?.cleanup || null);
      setLatestScan(data?.latest_scan || null);
      if (typeof data?.bling_api_connected === "boolean") {
        setBlingApiConnected(data.bling_api_connected);
      }

      const sid = data?.latest_scan?.scan_id;
      if (sid && sid !== lastScanIdRef.current) {
        lastScanIdRef.current = sid;
        loadResults(sid, searchResults);
      }
    } catch (err) {
      logger.error("image-cleaner status:", err);
    }
  }, [loadResults, searchResults]);

  useEffect(() => {
    loadStatus();
    pollRef.current = setInterval(loadStatus, POLL_MS);
    return () => clearInterval(pollRef.current);
  }, [loadStatus]);

  const startScan = async (overrideOpts = null) => {
    const reqScope = overrideOpts?.scope ?? scope;
    const reqMax = overrideOpts?.max_products ?? Number(maxProducts);
    const reqSku = overrideOpts?.sku_filter ?? skuFilter.trim();
    if (overrideOpts?.scope) setScope(overrideOpts.scope);
    if (overrideOpts?.max_products !== undefined) setMaxProducts(overrideOpts.max_products);
    try {
      const { data } = await api.post("/bling/image-cleaner/scan", {
        scope: reqScope,
        sku_filter: reqSku,
        max_products: reqMax,
        include_redundant_children: false,
      });
      if (data?.ok) {
        toast.success("Análise somente leitura iniciada via API do Bling");
        loadStatus();
      } else {
        toast.warning(data?.message || "Análise já em andamento");
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Falha ao iniciar análise");
    }
  };

  const testWebLogin = async () => {
    if (!blingUser.trim() || !blingPass.trim()) {
      toast.warning("Preencha usuário e senha web do Bling antes de testar");
      return;
    }
    setTestingLogin(true);
    setLoginTestResult(null);
    try {
      const { data } = await api.post("/bling/image-cleaner/test-login", {
        bling_user: blingUser.trim(),
        bling_pass: blingPass,
      });
      setLoginTestResult(data);
      if (data?.ok) toast.success(data.message || "Login web Bling validado!");
      else toast.error(data?.error || "Falha no login web do Bling");
    } catch (err) {
      const msg = err?.response?.data?.detail || "Erro ao testar login web do Bling";
      setLoginTestResult({ ok: false, error: msg });
      toast.error(msg);
    } finally {
      setTestingLogin(false);
    }
  };

  const stopScan = async () => {
    try {
      await api.post("/bling/image-cleaner/scan/stop");
      toast.info("Solicitação de parada enviada");
    } catch (err) {
      toast.error("Falha ao parar análise");
    }
  };

  const toggleProduct = (pid) => {
    setSelectedProducts((prev) => {
      const next = new Set(prev);
      if (next.has(pid)) next.delete(pid);
      else next.add(pid);
      return next;
    });
  };

  const toggleAllResults = () => {
    setSelectedProducts((prev) => {
      const ids = results.map((r) => r.product_id).filter(Boolean);
      const allSelected = ids.length > 0 && ids.every((id) => prev.has(id));
      const next = new Set(prev);
      if (allSelected) ids.forEach((id) => next.delete(id));
      else ids.forEach((id) => next.add(id));
      return next;
    });
  };

  const triggerSurgicalCleanup = async (dryRun) => {
    if (!blingUser.trim() || !blingPass.trim()) {
      toast.warning("Informe seu usuário e senha de login do Bling para acessar o Gerenciador de arquivos");
      return;
    }
    try {
      const pids = selectedProducts.size > 0 ? Array.from(selectedProducts) : null;
      const { data } = await api.post("/bling/image-cleaner/cleanup/surgical", {
        bling_user: blingUser.trim(),
        bling_pass: blingPass,
        scan_id: latestScan?.scan_id || null,
        product_ids: pids,
        dry_run: dryRun,
        max_deletes: Number(maxDeletes) || 300,
      });
      if (data?.ok) {
        toast.success(
          dryRun
            ? "Simulação (Dry-Run) iniciada — nenhum arquivo será apagado"
            : "Limpeza cirúrgica iniciada no Gerenciador de arquivos do Bling"
        );
        setConfirmRealDelete(null);
        loadStatus();
      } else {
        toast.warning(data?.message || "Limpeza já em execução");
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Falha ao iniciar limpeza cirúrgica");
    }
  };

  const triggerPeriodCleanup = async (dryRun) => {
    if (!blingUser.trim() || !blingPass.trim()) {
      toast.warning("Informe seu usuário e senha de login do Bling");
      return;
    }
    try {
      const { data } = await api.post("/bling/image-cleaner/cleanup/period", {
        bling_user: blingUser.trim(),
        bling_pass: blingPass,
        start_date: startDate.trim(),
        end_date: endDate.trim(),
        scan_id: latestScan?.scan_id || null,
        dry_run: dryRun,
        max_pages: Number(maxPages) || 20,
        max_deletes: Number(maxDeletes) || 500,
      });
      if (data?.ok) {
        toast.success(
          dryRun
            ? "Simulação por período iniciada (sem apagar nada)"
            : "Limpeza segura por período iniciada no Gerenciador de arquivos"
        );
        setConfirmRealDelete(null);
        loadStatus();
      } else {
        toast.warning(data?.message || "Limpeza já em execução");
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Falha ao iniciar limpeza por período");
    }
  };

  const stopCleanup = async () => {
    try {
      await api.post("/bling/image-cleaner/cleanup/stop");
      toast.info("Parada da limpeza solicitada");
    } catch (err) {
      toast.error("Falha ao parar limpeza");
    }
  };

  const scanRunning = Boolean(scanState?.running);
  const cleanupRunning = Boolean(cleanupState?.running);
  const completeCatalogReady = Boolean(latestScan?.complete && latestScan?.scope === "all");
  const scanTotal = Number(scanState?.candidates_total || 0);
  const scanDone = Number(scanState?.products_scanned || 0);
  const scanPct = scanTotal > 0 ? Math.min(100, Math.round((scanDone / scanTotal) * 100)) : 0;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight flex items-center gap-2.5 text-zinc-900">
            <ImageOff className="h-6 w-6 text-[#EE7B22]" />
            Limpeza de Imagens Duplicadas (Bling)
          </h1>
          <p className="text-sm text-zinc-600 mt-1">
            Analisa visualmente (SHA-256 + hash perceptual) imagens repetidas nos produtos/variações e apaga
            apenas cópias excedentes no <strong>Gerenciador de arquivos</strong> do Bling para liberar armazenamento com segurança.
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs font-medium bg-emerald-50 text-emerald-800 border border-emerald-200 rounded-md px-3 py-2">
          <ShieldCheck className="h-4 w-4 text-emerald-600 shrink-0" />
          <span>Escudo Anti-Perda: a 1ª cópia de cada foto única é sempre protegida</span>
        </div>
      </div>

      {/* Connection Status Explanation Strip */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div className={`rounded-md border p-3.5 flex items-start gap-3 ${
          blingApiConnected === false
            ? "bg-rose-50 border-rose-200"
            : "bg-emerald-50/70 border-emerald-200"
        }`}>
          <Plug className={`h-4 w-4 shrink-0 mt-0.5 ${
            blingApiConnected === false ? "text-rose-600" : "text-emerald-600"
          }`} />
          <div className="text-xs">
            <div className="font-semibold text-zinc-900 flex items-center gap-2">
              <span>Etapa 1 (Análise): API Bling</span>
              <span className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                blingApiConnected === false
                  ? "bg-rose-100 text-rose-800"
                  : "bg-emerald-100 text-emerald-800"
              }`}>
                {blingApiConnected === null
                  ? "Verificando..."
                  : blingApiConnected
                    ? "Conectada automaticamente"
                    : "Desconectada"}
              </span>
            </div>
            <p className="text-zinc-600 mt-0.5">
              Usa a mesma conexão OAuth do robô na Bling para ler produtos e detectar fotos repetidas. Não precisa digitar senha aqui.
            </p>
          </div>
        </div>

        <div className="rounded-md border border-zinc-200 bg-zinc-50/80 p-3.5 flex items-start gap-3">
          <KeyRound className="h-4 w-4 shrink-0 mt-0.5 text-[#B94F0A]" />
          <div className="text-xs">
            <div className="font-semibold text-zinc-900">
              Etapa 2 (Exclusão): Por que pede login web do Bling?
            </div>
            <p className="text-zinc-600 mt-0.5">
              A API oficial do Bling <strong>não possui comando para apagar arquivos</strong> do armazenamento. Por isso, somente na hora de apagar, o robô entra no <em>Gerenciador de arquivos</em> do Bling.
            </p>
          </div>
        </div>
      </div>

      {/* Step 1: Read-only Analyzer */}
      <div className="bg-white border border-border rounded-md p-5 shadow-sm space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <div className="text-xs font-semibold uppercase tracking-wider text-[#B94F0A]">Etapa 1 · Somente Leitura (API Bling)</div>
            <h2 className="text-lg font-semibold text-zinc-900">Analisar imagens duplicadas ou triplicadas</h2>
          </div>
          {scanRunning && (
            <span className="inline-flex items-center gap-1.5 text-xs font-medium px-2.5 py-1 rounded-full bg-amber-50 text-amber-800 border border-amber-200">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {scanState?.phase === "listing"
                ? `Listando pág. ${scanState?.pages_listed || 1} (${scanState?.candidates_total || 0} encontrados)...`
                : `Analisando ${scanDone}/${scanTotal || "?"} (${scanPct}%)...`}
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">Escopo da análise</label>
            <select
              value={scope}
              onChange={(e) => {
                const v = e.target.value;
                setScope(v);
                if (v === "all") setMaxProducts(0);
              }}
              disabled={scanRunning}
              className="w-full h-9 rounded-md border border-zinc-300 bg-white px-2.5 text-sm"
            >
              <option value="variations">Produtos com Variações (Rápido)</option>
              <option value="all">Catálogo Completo (Ativa limpeza por período)</option>
            </select>
          </div>

          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">SKU ou ID Bling (opcional p/ teste)</label>
            <input
              type="text"
              value={skuFilter}
              onChange={(e) => setSkuFilter(e.target.value)}
              disabled={scanRunning}
              placeholder="Ex: AM-8582 ou 16743995749"
              className="w-full h-9 rounded-md border border-zinc-300 px-2.5 text-sm"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">Limite de produtos</label>
            <select
              value={maxProducts}
              onChange={(e) => setMaxProducts(Number(e.target.value))}
              disabled={scanRunning}
              className="w-full h-9 rounded-md border border-zinc-300 bg-white px-2.5 text-sm"
            >
              <option value={50}>Até 50 produtos</option>
              <option value={200}>Até 200 produtos</option>
              <option value={500}>Até 500 produtos</option>
              <option value={0}>Sem limite (Catálogo completo)</option>
            </select>
          </div>

          <div className="flex items-end gap-2">
            {!scanRunning ? (
              <button
                onClick={() => startScan()}
                className="flex-1 h-9 inline-flex items-center justify-center gap-2 rounded-md bg-[#EE7B22] hover:bg-[#d96c18] text-white text-sm font-medium px-4 transition-colors"
              >
                <Play className="h-4 w-4" />
                Analisar Agora
              </button>
            ) : (
              <button
                onClick={stopScan}
                className="flex-1 h-9 inline-flex items-center justify-center gap-2 rounded-md bg-rose-600 hover:bg-rose-700 text-white text-sm font-medium px-4"
              >
                <Square className="h-4 w-4" />
                Parar
              </button>
            )}
          </div>
        </div>

        <div className="text-xs text-emerald-800 bg-emerald-50/70 border border-emerald-200 rounded-md px-3 py-2 flex items-start gap-2">
          <ShieldCheck className="h-4 w-4 text-emerald-600 shrink-0 mt-0.5" />
          <span>
            <strong>Proteção por SKU ativa:</strong> imagens das variações <strong>nunca</strong> são consideradas duplicadas
            só por coincidirem com o produto pai ou com outra variação. Só é marcada como duplicata/triplicata quando a{" "}
            <strong>mesma foto aparece repetida 2x ou 3x dentro do mesmo SKU</strong> — e o robô também verifica se{" "}
            <strong>cada SKU (pai e variações) tem foto cadastrada</strong>.
          </span>
        </div>

        {scanState?.error && (
          <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded p-2.5 flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>Erro na análise: {scanState.error}</span>
          </div>
        )}

        {/* Live Progress Bar & Activity Log for Step 1 */}
        {scanState && scanState.phase !== "idle" && (
          <div className="border border-zinc-200 rounded-md p-3.5 bg-zinc-50/70 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="font-semibold text-zinc-800 flex items-center gap-2">
                {scanRunning ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-[#EE7B22]" />
                ) : scanState.phase === "done" ? (
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <AlertTriangle className="h-3.5 w-3.5 text-amber-600" />
                )}
                {scanState.phase === "listing" && (
                  <span>
                    Lendo catálogo na API Bling — página <strong>{scanState.pages_listed || 1}</strong> ·{" "}
                    <strong>{scanTotal}</strong> produto(s) encontrado(s) até agora
                  </span>
                )}
                {scanState.phase === "analyzing" && (
                  <span>
                    Analisando imagens: <strong>{scanDone}</strong> de <strong>{scanTotal}</strong> ({scanPct}%)
                    {scanState.current_sku ? ` · Atual: ${scanState.current_sku}` : ""}
                  </span>
                )}
                {scanState.phase === "done" && (
                  <span className="text-emerald-800">
                    Análise concluída! {scanDone} produto(s) verificado(s), {scanState.duplicates_found || 0} duplicata(s) encontrada(s).
                  </span>
                )}
                {scanState.phase === "stopped" && (
                  <span className="text-amber-800">Análise interrompida pelo usuário ({scanDone} produto(s) verificado(s)).</span>
                )}
                {scanState.phase === "error" && (
                  <span className="text-rose-800">Análise encerrada com erro.</span>
                )}
              </div>
              {scanState.phase === "analyzing" && (
                <span className="font-mono text-zinc-600">{scanPct}%</span>
              )}
            </div>

            {scanRunning && (
              <div className="w-full h-2 bg-zinc-200 rounded-full overflow-hidden">
                {scanState.phase === "listing" ? (
                  <div className="h-full w-1/3 bg-[#EE7B22] rounded-full animate-pulse" />
                ) : (
                  <div
                    className="h-full bg-[#EE7B22] rounded-full transition-all duration-300"
                    style={{ width: `${Math.max(4, scanPct)}%` }}
                  />
                )}
              </div>
            )}

            {(scanState.recent_logs || []).length > 0 && (
              <div className="bg-zinc-900 text-zinc-100 rounded p-2.5 font-mono text-[11px] max-h-36 overflow-y-auto space-y-0.5">
                {scanState.recent_logs.map((line, idx) => (
                  <div key={idx}>{line}</div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* KPI Summary */}
      {(latestScan || scanState?.products_scanned > 0) && (
        <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
          <div className="bg-white border border-border rounded-md p-4">
            <div className="text-xs text-zinc-500 uppercase font-medium">Produtos Analisados</div>
            <div className="text-2xl font-bold text-zinc-900 mt-1">
              {scanRunning ? scanState?.products_scanned : (latestScan?.products_scanned ?? 0)}
            </div>
            <div className="text-xs text-zinc-500 mt-0.5">
              {scanRunning ? (scanState?.skus_checked ?? 0) : (latestScan?.skus_checked ?? 0)} SKUs (pai + variações)
            </div>
          </div>

          <div className={`bg-white border rounded-md p-4 ${
            (scanRunning ? (scanState?.skus_without_photos ?? 0) : (latestScan?.skus_without_photos ?? 0)) > 0
              ? "border-amber-300"
              : "border-emerald-200"
          }`}>
            <div className="text-xs text-zinc-500 uppercase font-medium">Cobertura por SKU</div>
            <div className="text-2xl font-bold text-emerald-700 mt-1">
              {scanRunning ? (scanState?.skus_with_photos ?? 0) : (latestScan?.skus_with_photos ?? 0)}
              <span className="text-sm font-normal text-zinc-500">
                /{scanRunning ? (scanState?.skus_checked ?? 0) : (latestScan?.skus_checked ?? 0)}
              </span>
            </div>
            <div className={`text-xs mt-0.5 font-medium ${
              (scanRunning ? (scanState?.skus_without_photos ?? 0) : (latestScan?.skus_without_photos ?? 0)) > 0
                ? "text-amber-700"
                : "text-emerald-700"
            }`}>
              {(scanRunning ? (scanState?.skus_without_photos ?? 0) : (latestScan?.skus_without_photos ?? 0)) > 0
                ? `${scanRunning ? scanState?.skus_without_photos : latestScan?.skus_without_photos} SKU(s) sem foto no Bling`
                : "Todos os SKUs têm foto"}
            </div>
          </div>

          <div className="bg-white border border-border rounded-md p-4">
            <div className="text-xs text-zinc-500 uppercase font-medium">Imagens Verificadas</div>
            <div className="text-2xl font-bold text-zinc-900 mt-1">
              {scanRunning ? scanState?.images_analyzed : (latestScan?.total_images ?? 0)}
            </div>
            <div className="text-xs text-zinc-500 mt-0.5">
              Escopo: {(scanRunning ? scanState?.scope : latestScan?.scope) === "all" ? "Catálogo completo" : "Variações"}
            </div>
          </div>

          <div className="bg-white border border-rose-200 rounded-md p-4">
            <div className="text-xs text-rose-600 uppercase font-medium">Duplicatas / Triplicatas</div>
            <div className="text-2xl font-bold text-rose-700 mt-1">
              {scanRunning ? scanState?.duplicates_found : (latestScan?.total_duplicates ?? 0)}
            </div>
            <div className="text-xs text-rose-600 mt-0.5">
              em {scanRunning ? scanState?.affected_products : (latestScan?.affected_products_count ?? 0)} produtos afetados
            </div>
          </div>

          <div className="bg-white border border-emerald-200 rounded-md p-4">
            <div className="text-xs text-emerald-700 uppercase font-medium">Fotos Únicas Protegidas</div>
            <div className="text-2xl font-bold text-emerald-700 mt-1">
              {scanRunning ? scanState?.protected_count : (latestScan?.total_protected ?? 0)}
            </div>
            <div className="text-xs text-emerald-700 mt-0.5">
              {completeCatalogReady ? "Whitelist completa pronta" : "Protegidas no escopo analisado"}
            </div>
          </div>
        </div>
      )}

      {/* Step 2: Cleanup Panel */}
      <div className="bg-white border border-border rounded-md p-5 shadow-sm space-y-4">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-2">
          <div>
            <div className="text-xs font-semibold uppercase tracking-wider text-[#B94F0A]">Etapa 2 · Gerenciador de Arquivos do Bling</div>
            <h2 className="text-lg font-semibold text-zinc-900">Apagar imagens repetidas com segurança</h2>
          </div>

          <div className="inline-flex rounded-md border border-zinc-200 p-0.5 bg-zinc-50">
            <button
              onClick={() => setTab("surgical")}
              className={`px-3 py-1.5 text-xs font-medium rounded-sm flex items-center gap-1.5 ${
                tab === "surgical" ? "bg-white text-[#B94F0A] shadow-sm" : "text-zinc-600 hover:text-zinc-900"
              }`}
            >
              <Layers className="h-3.5 w-3.5" />
              Limpeza Cirúrgica (Recomendado)
            </button>
            <button
              onClick={() => setTab("period")}
              className={`px-3 py-1.5 text-xs font-medium rounded-sm flex items-center gap-1.5 ${
                tab === "period" ? "bg-white text-[#B94F0A] shadow-sm" : "text-zinc-600 hover:text-zinc-900"
              }`}
            >
              <Calendar className="h-3.5 w-3.5" />
              Limpeza por Período (Órfãos + Duplicatas)
            </button>
          </div>
        </div>

        {/* Bling Web Credentials (same pattern as CategoryMapping) */}
        <div className="bg-zinc-50 border border-zinc-200 rounded-md p-3 space-y-3">
          <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">Usuário / E-mail Bling (login web)</label>
            <input
              type="text"
              value={blingUser}
              onChange={(e) => setBlingUser(e.target.value)}
              disabled={cleanupRunning || testingLogin}
              placeholder="totyshopvendas@gmail.com"
              className="w-full h-9 rounded-md border border-zinc-300 bg-white px-2.5 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">Senha Bling (não é salva no banco)</label>
            <input
              type="password"
              value={blingPass}
              onChange={(e) => setBlingPass(e.target.value)}
              disabled={cleanupRunning || testingLogin}
              placeholder="••••••••"
              className="w-full h-9 rounded-md border border-zinc-300 bg-white px-2.5 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">Limite de exclusões por rodada</label>
            <input
              type="number"
              min={1}
              max={5000}
              value={maxDeletes}
              onChange={(e) => setMaxDeletes(Number(e.target.value))}
              disabled={cleanupRunning}
              className="w-full h-9 rounded-md border border-zinc-300 bg-white px-2.5 text-sm"
            />
          </div>
          <div className="flex items-end">
            <button
              type="button"
              onClick={testWebLogin}
              disabled={cleanupRunning || testingLogin || !blingUser.trim() || !blingPass.trim()}
              className="w-full h-9 inline-flex items-center justify-center gap-1.5 rounded-md border border-zinc-300 bg-white hover:bg-zinc-100 disabled:opacity-50 text-zinc-800 text-xs font-medium px-3"
            >
              {testingLogin ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <KeyRound className="h-3.5 w-3.5 text-[#EE7B22]" />
              )}
              {testingLogin ? "Testando..." : "Testar Login Web"}
            </button>
          </div>
          </div>

          {loginTestResult && (
            <div className={`text-xs rounded px-3 py-2 flex items-center gap-2 border ${
              loginTestResult.ok
                ? "bg-emerald-50 border-emerald-200 text-emerald-800"
                : "bg-rose-50 border-rose-200 text-rose-800"
            }`}>
              {loginTestResult.ok ? (
                <CheckCircle2 className="h-4 w-4 text-emerald-600 shrink-0" />
              ) : (
                <AlertTriangle className="h-4 w-4 text-rose-600 shrink-0" />
              )}
              <span>{loginTestResult.ok ? loginTestResult.message : loginTestResult.error}</span>
            </div>
          )}
        </div>

        {tab === "surgical" ? (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs text-zinc-600">
                {selectedProducts.size > 0
                  ? `${selectedProducts.size} produto(s) selecionado(s) na tabela abaixo.`
                  : `Nenhum produto filtrado — serão limpas todas as duplicatas encontradas (${latestScan?.total_duplicates ?? 0} arquivos).`}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  onClick={() => triggerSurgicalCleanup(true)}
                  disabled={cleanupRunning || !latestScan?.total_duplicates}
                  className="h-9 inline-flex items-center gap-1.5 rounded-md border border-zinc-300 bg-white hover:bg-zinc-50 disabled:opacity-50 text-zinc-800 text-xs font-medium px-3"
                >
                  <Eye className="h-3.5 w-3.5" />
                  Simular (Dry-Run)
                </button>
                {!cleanupRunning ? (
                  <button
                    onClick={() => setConfirmRealDelete("surgical")}
                    disabled={!latestScan?.total_duplicates}
                    className="h-9 inline-flex items-center gap-1.5 rounded-md bg-rose-600 hover:bg-rose-700 disabled:opacity-50 text-white text-xs font-medium px-4"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    Apagar Duplicatas no Bling
                  </button>
                ) : (
                  <button
                    onClick={stopCleanup}
                    className="h-9 inline-flex items-center gap-1.5 rounded-md bg-zinc-800 hover:bg-zinc-900 text-white text-xs font-medium px-4"
                  >
                    <Square className="h-3.5 w-3.5" />
                    Parar Limpeza
                  </button>
                )}
              </div>
            </div>

            {/* Affected Products Table */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="inline-flex rounded-md border border-zinc-200 p-0.5 bg-zinc-50">
                  <button
                    type="button"
                    onClick={() => {
                      setResultsView("duplicates");
                      loadResults(latestScan?.scan_id, searchResults, "duplicates");
                    }}
                    className={`px-2.5 py-1 text-xs font-medium rounded-sm ${
                      resultsView === "duplicates" ? "bg-white text-[#B94F0A] shadow-sm" : "text-zinc-600"
                    }`}
                  >
                    Com Duplicatas ({latestScan?.affected_products_count ?? 0})
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setResultsView("missing");
                      loadResults(latestScan?.scan_id, searchResults, "missing");
                    }}
                    className={`px-2.5 py-1 text-xs font-medium rounded-sm ${
                      resultsView === "missing" ? "bg-white text-amber-700 shadow-sm" : "text-zinc-600"
                    }`}
                  >
                    SKUs sem Foto ({latestScan?.missing_photo_products_count ?? 0})
                  </button>
                </div>
                <div className="relative flex-1 max-w-sm">
                  <Search className="h-4 w-4 text-zinc-400 absolute left-2.5 top-2.5" />
                  <input
                    type="text"
                    value={searchResults}
                    onChange={(e) => {
                      setSearchResults(e.target.value);
                      loadResults(latestScan?.scan_id, e.target.value, resultsView);
                    }}
                    placeholder="Filtrar por SKU, nome ou ID..."
                    className="w-full h-9 pl-8 pr-3 rounded-md border border-zinc-300 text-sm"
                  />
                </div>
                <button
                  onClick={() => loadResults(latestScan?.scan_id, searchResults, resultsView)}
                  className="h-9 px-3 rounded-md border border-zinc-300 text-xs font-medium text-zinc-700 hover:bg-zinc-50 inline-flex items-center gap-1.5"
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  Atualizar lista
                </button>
              </div>

              <div className="border border-zinc-200 rounded-md overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-zinc-50 text-xs uppercase text-zinc-500 border-b border-zinc-200">
                    <tr>
                      <th className="p-2.5 text-left w-10">
                        <input
                          type="checkbox"
                          checked={results.length > 0 && results.every((r) => selectedProducts.has(r.product_id))}
                          onChange={toggleAllResults}
                        />
                      </th>
                      <th className="p-2.5 text-left">SKU / Produto</th>
                      <th className="p-2.5 text-center">Variações</th>
                      <th className="p-2.5 text-center">Antes → Depois</th>
                      <th className="p-2.5 text-center">Duplicatas</th>
                      <th className="p-2.5 text-left">Detalhes das Galerias</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-100">
                    {results.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="p-6 text-center text-zinc-500 text-xs">
                          {latestScan
                            ? (resultsView === "missing"
                              ? "Ótimo! Todos os SKUs (pai e variações) analisados possuem foto cadastrada no Bling."
                              : "Nenhuma imagem duplicada/triplicada encontrada dentro do mesmo SKU no escopo analisado.")
                            : "Clique em 'Analisar Agora' na Etapa 1 para mapear imagens duplicadas/triplicadas."}
                        </td>
                      </tr>
                    ) : (
                      results.map((item) => (
                        <tr key={item.product_id} className="hover:bg-zinc-50/70">
                          <td className="p-2.5 align-top">
                            <input
                              type="checkbox"
                              checked={selectedProducts.has(item.product_id)}
                              onChange={() => toggleProduct(item.product_id)}
                            />
                          </td>
                          <td className="p-2.5 align-top">
                            <div className="font-mono text-xs font-semibold text-zinc-900">{item.sku || `#${item.product_id}`}</div>
                            <div className="text-xs text-zinc-600 line-clamp-2 max-w-xs">{item.nome}</div>
                          </td>
                          <td className="p-2.5 text-center align-top text-xs text-zinc-700">
                            {item.variation_count || 0}
                          </td>
                          <td className="p-2.5 text-center align-top">
                            <span className="font-mono text-xs bg-zinc-100 px-2 py-0.5 rounded">
                              {item.total_images} → <strong className="text-emerald-700">{item.kept_count}</strong>
                            </span>
                          </td>
                          <td className="p-2.5 text-center align-top">
                            <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200">
                              -{item.duplicate_count}
                            </span>
                          </td>
                          <td className="p-2.5 align-top">
                            <div className="space-y-1">
                              {(item.galleries || [])
                                .filter((g) => (resultsView === "missing" ? g.missing_photos : g.duplicates > 0))
                                .slice(0, 6)
                                .map((g) => (
                                <div key={g.entity_id} className="text-xs text-zinc-600 flex items-center gap-2">
                                  <span className="font-mono text-[11px] text-zinc-800">{g.sku || g.variation_label || "Pai"}</span>
                                  {g.missing_photos ? (
                                    <span className="text-amber-700 font-medium">SEM FOTO (0 fotos no Bling)</span>
                                  ) : (
                                    <span>({g.total} → {g.kept} fotos mantidas, -{g.duplicates} repetidas)</span>
                                  )}
                                </div>
                              ))}
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
              {resultsMeta?.total > results.length && (
                <div className="text-xs text-zinc-500">
                  Mostrando {results.length} de {resultsMeta.total} produtos com duplicatas.
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div className={`p-3 rounded-md border text-xs flex items-start gap-2.5 ${
              completeCatalogReady
                ? "bg-emerald-50 border-emerald-200 text-emerald-800"
                : "bg-amber-50 border-amber-200 text-amber-800"
            }`}>
              {completeCatalogReady ? (
                <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5 text-emerald-600" />
              ) : (
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-600" />
              )}
              <div>
                {completeCatalogReady ? (
                  <>
                    <strong>Escudo Anti-Perda pronto!</strong> Catálogo completo analisado ({latestScan.total_protected} fotos
                    ativas protegidas). O robô filtrará o período no Gerenciador de arquivos e apagará somente arquivos
                    duplicados ou órfãos (sem vínculo com nenhum produto ativo).
                  </>
                ) : (
                  <div className="space-y-2">
                    <div>
                      <strong>Obrigatório antes da limpeza por período:</strong> execute a Etapa 1 com escopo{" "}
                      <strong>"Catálogo Completo"</strong> e <strong>"Sem limite"</strong> para mapear 100% das fotos ativas
                      do Bling. Isso garante que nenhuma foto em uso seja apagada por engano.
                    </div>
                    <button
                      type="button"
                      disabled={scanRunning}
                      onClick={() => startScan({ scope: "all", max_products: 0, sku_filter: "" })}
                      className="h-7 px-3 rounded bg-[#EE7B22] hover:bg-[#d96c18] disabled:opacity-50 text-white text-xs font-medium inline-flex items-center gap-1.5"
                    >
                      <Play className="h-3 w-3" />
                      {scanRunning ? "Análise já em andamento..." : "Rodar Análise de Catálogo Completo agora"}
                    </button>
                  </div>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              <div>
                <label className="block text-xs font-medium text-zinc-600 mb-1">Início do período (DD/MM/AAAA)</label>
                <input
                  type="text"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  disabled={cleanupRunning}
                  placeholder="01/06/2025"
                  className="w-full h-9 rounded-md border border-zinc-300 px-2.5 text-sm font-mono"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-zinc-600 mb-1">Fim do período (DD/MM/AAAA)</label>
                <input
                  type="text"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  disabled={cleanupRunning}
                  placeholder="31/10/2026"
                  className="w-full h-9 rounded-md border border-zinc-300 px-2.5 text-sm font-mono"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-zinc-600 mb-1">Máx. páginas por rodada</label>
                <input
                  type="number"
                  min={1}
                  max={500}
                  value={maxPages}
                  onChange={(e) => setMaxPages(Number(e.target.value))}
                  disabled={cleanupRunning}
                  className="w-full h-9 rounded-md border border-zinc-300 px-2.5 text-sm"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                onClick={() => triggerPeriodCleanup(true)}
                disabled={cleanupRunning || !completeCatalogReady}
                className="h-9 inline-flex items-center gap-1.5 rounded-md border border-zinc-300 bg-white hover:bg-zinc-50 disabled:opacity-50 text-zinc-800 text-xs font-medium px-3"
              >
                <Eye className="h-3.5 w-3.5" />
                Simular Período (Dry-Run)
              </button>
              {!cleanupRunning ? (
                <button
                  onClick={() => setConfirmRealDelete("period")}
                  disabled={!completeCatalogReady}
                  className="h-9 inline-flex items-center gap-1.5 rounded-md bg-rose-600 hover:bg-rose-700 disabled:opacity-50 text-white text-xs font-medium px-4"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  Apagar Órfãos e Duplicatas do Período
                </button>
              ) : (
                <button
                  onClick={stopCleanup}
                  className="h-9 inline-flex items-center gap-1.5 rounded-md bg-zinc-800 hover:bg-zinc-900 text-white text-xs font-medium px-4"
                >
                  <Square className="h-3.5 w-3.5" />
                  Parar Limpeza
                </button>
              )}
            </div>
          </div>
        )}

        {/* Confirmation Banner before real deletion */}
        {confirmRealDelete && (
          <div className="border-2 border-rose-300 bg-rose-50 rounded-md p-4 space-y-3">
            <div className="flex items-start gap-2 text-sm text-rose-900">
              <AlertTriangle className="h-5 w-5 text-rose-600 shrink-0 mt-0.5" />
              <div>
                <strong>Confirmar exclusão definitiva no Bling?</strong>
                <p className="text-xs text-rose-800 mt-1">
                  {confirmRealDelete === "surgical"
                    ? `O robô vai apagar no Gerenciador de arquivos do Bling apenas as cópias duplicadas/triplicadas identificadas (limite desta rodada: ${maxDeletes}), mantendo todas as fotos únicas protegidas.`
                    : `O robô vai filtrar ${startDate} até ${endDate} no Gerenciador de arquivos e apagar até ${maxDeletes} arquivos duplicados ou órfãos (sem vínculo com nenhum produto ativo).`}
                  {" "}Dica: se quiser conferir antes, use primeiro o botão <strong>Simular (Dry-Run)</strong>.
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <button
                onClick={() =>
                  confirmRealDelete === "surgical"
                    ? triggerSurgicalCleanup(false)
                    : triggerPeriodCleanup(false)
                }
                className="h-8 px-4 rounded-md bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold"
              >
                Sim, apagar agora no Bling
              </button>
              <button
                onClick={() => setConfirmRealDelete(null)}
                className="h-8 px-3 rounded-md border border-zinc-300 bg-white hover:bg-zinc-50 text-zinc-700 text-xs font-medium"
              >
                Cancelar
              </button>
            </div>
          </div>
        )}

        {/* Live Cleanup Progress & Log */}
        {cleanupState && cleanupState.phase !== "idle" && (
          <div className="border border-zinc-200 rounded-md p-4 bg-zinc-50/70 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs font-semibold uppercase tracking-wider text-zinc-700 flex items-center gap-2">
                {cleanupRunning && <Loader2 className="h-3.5 w-3.5 animate-spin text-[#EE7B22]" />}
                Status da Limpeza ({cleanupState.mode === "period" ? "Período" : "Cirúrgica"}
                {cleanupState.dry_run ? " · SIMULAÇÃO" : " · REAL"})
              </div>
              <span className="text-xs font-mono text-zinc-600">fase: {cleanupState.phase}</span>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-xs">
              <div className="bg-white border border-zinc-200 rounded p-2">
                <div className="text-zinc-500">Processados</div>
                <div className="font-bold text-zinc-900 text-base">{cleanupState.processed || 0}</div>
              </div>
              <div className="bg-white border border-zinc-200 rounded p-2">
                <div className="text-zinc-500">{cleanupState.dry_run ? "Seriam apagados" : "Apagados"}</div>
                <div className="font-bold text-rose-700 text-base">
                  {cleanupState.dry_run ? (cleanupState.would_delete || 0) : (cleanupState.deleted || 0)}
                </div>
              </div>
              <div className="bg-white border border-zinc-200 rounded p-2">
                <div className="text-zinc-500">Protegidos (pulados)</div>
                <div className="font-bold text-emerald-700 text-base">{cleanupState.protected_skipped || 0}</div>
              </div>
              <div className="bg-white border border-zinc-200 rounded p-2">
                <div className="text-zinc-500">Não encontrados</div>
                <div className="font-bold text-zinc-700 text-base">{cleanupState.not_found || 0}</div>
              </div>
              <div className="bg-white border border-zinc-200 rounded p-2">
                <div className="text-zinc-500">Falhas</div>
                <div className="font-bold text-amber-700 text-base">{cleanupState.failed || 0}</div>
              </div>
            </div>

            {cleanupState.error && (
              <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded p-2">
                Erro: {cleanupState.error}
              </div>
            )}

            {(cleanupState.recent_actions || []).length > 0 && (
              <div className="bg-zinc-900 text-zinc-100 rounded p-3 font-mono text-[11px] max-h-48 overflow-y-auto space-y-1">
                {cleanupState.recent_actions.map((line, i) => (
                  <div key={i}>{line}</div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
