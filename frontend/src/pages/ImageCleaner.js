import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  ImageOff, Search, Play, Square, ShieldCheck, Copy, Check, ExternalLink, Download,
  Loader2, CheckCircle2, AlertTriangle, RefreshCw, Plug, ChevronDown, Trash2,
} from "lucide-react";
import { api } from "@/lib/api";
import { logger } from "@/lib/logger";

const POLL_MS = 3000;
const BLING_FILES_MANAGER_URL = "https://www.bling.com.br/anexos.gerenciador.php";

export default function ImageCleanerPage() {
  // Passo 1: Análise somente leitura via API Bling
  const [scope, setScope] = useState("all");
  const [skuFilter, setSkuFilter] = useState("");
  const [maxProducts, setMaxProducts] = useState(0);

  // Estado ao vivo
  const [scanState, setScanState] = useState(null);
  const [latestScan, setLatestScan] = useState(null);
  const [blingApiConnected, setBlingApiConnected] = useState(null);
  const [results, setResults] = useState([]);
  const [resultsMeta, setResultsMeta] = useState(null);
  const [resultsView, setResultsView] = useState("duplicates"); // "duplicates" | "missing"
  const [searchResults, setSearchResults] = useState("");
  const [selectedProducts, setSelectedProducts] = useState(new Set());

  // Passo 2: Comando pronto por anexo_id (sem senha / sem 2FA)
  const [maxDeletes, setMaxDeletes] = useState(5000);
  const [generatingScript, setGeneratingScript] = useState(false);
  const [scriptData, setScriptData] = useState(null);
  const [copied, setCopied] = useState(false);

  // Avançado (recolhido): servidor web
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [blingUser, setBlingUser] = useState("");
  const [blingPass, setBlingPass] = useState("");
  const [cleanupState, setCleanupState] = useState(null);
  const [exportState, setExportState] = useState(null);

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
      setExportState(data?.export || null);
      setLatestScan(data?.latest_scan || null);
      if (typeof data?.bling_api_connected === "boolean") {
        setBlingApiConnected(data.bling_api_connected);
      }

      const sid = data?.latest_scan?.scan_id;
      if (sid && sid !== lastScanIdRef.current) {
        lastScanIdRef.current = sid;
        setScriptData(null);
        loadResults(sid, searchResults, resultsView);
      }
    } catch (err) {
      logger.error("image-cleaner status:", err);
    }
  }, [loadResults, searchResults, resultsView]);

  useEffect(() => {
    loadStatus();
    pollRef.current = setInterval(loadStatus, POLL_MS);
    return () => clearInterval(pollRef.current);
  }, [loadStatus]);

  const startScan = async () => {
    try {
      setScriptData(null);
      setSelectedProducts(new Set());
      const { data } = await api.post("/bling/image-cleaner/scan", {
        scope,
        sku_filter: skuFilter.trim(),
        max_products: Number(maxProducts),
        include_redundant_children: false,
      });
      if (data?.ok) {
        toast.success("Análise iniciada via API do Bling (somente leitura)");
        loadStatus();
      } else {
        toast.warning(data?.message || "Análise já em andamento");
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Falha ao iniciar análise");
    }
  };

  const stopScan = async () => {
    try {
      await api.post("/bling/image-cleaner/scan/stop");
      toast.info("Parada solicitada");
    } catch {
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
    setScriptData(null);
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
    setScriptData(null);
  };

  const copyText = async (text) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 3000);
      return true;
    } catch {
      return false;
    }
  };

  const generateAndCopyScript = async (mode = "structure") => {
    setGeneratingScript(true);
    try {
      const pids = selectedProducts.size > 0 ? Array.from(selectedProducts) : null;
      const { data } = await api.post("/bling/image-cleaner/browser-script", {
        scan_id: latestScan?.scan_id || null,
        product_ids: pids,
        max_deletes: Number(maxDeletes) || 5000,
        mode,
      });
      if (!data?.ok) {
        toast.error(data?.error || "Não foi possível gerar o comando");
        return;
      }
      setScriptData(data);
      if (!data.count || !data.script) {
        toast.info(data.message || "Nenhuma imagem repetida para apagar");
        return;
      }
      const okCopy = await copyText(data.script);
      if (okCopy) {
        toast.success(`Comando copiado com ${data.count} imagens para a limpeza! Agora cole no Console do Bling.`);
      } else {
        toast.info(`Comando pronto com ${data.count} IDs repetidos — copie na caixa abaixo.`);
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Erro ao gerar comando de limpeza");
    } finally {
      setGeneratingScript(false);
    }
  };

  const triggerServerSurgical = async () => {
    if (!blingUser.trim() || !blingPass.trim()) {
      toast.warning("Informe e-mail/usuário e senha web do Bling");
      return;
    }
    try {
      const pids = selectedProducts.size > 0 ? Array.from(selectedProducts) : null;
      const { data } = await api.post("/bling/image-cleaner/cleanup/surgical", {
        bling_user: blingUser.trim(),
        bling_pass: blingPass,
        scan_id: latestScan?.scan_id || null,
        product_ids: pids,
        dry_run: false,
        max_deletes: Number(maxDeletes) || 5000,
      });
      if (data?.ok) {
        toast.success("Limpeza via servidor iniciada");
        loadStatus();
      } else {
        toast.warning(data?.message || "Limpeza já em andamento");
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Falha ao iniciar limpeza via servidor");
    }
  };

  const scanRunning = Boolean(scanState?.running);
  const cleanupRunning = Boolean(cleanupState?.running);
  const scanTotal = Number(scanState?.candidates_total || 0);
  const scanDone = Number(scanState?.products_scanned || 0);
  const scanPct = scanTotal > 0 ? Math.min(100, Math.round((scanDone / scanTotal) * 100)) : 0;

  const totalDuplicates = scanRunning
    ? (scanState?.duplicates_found ?? 0)
    : (latestScan?.total_duplicates ?? 0);
  const skusChecked = scanRunning
    ? (scanState?.skus_checked ?? 0)
    : (latestScan?.skus_checked ?? 0);
  const skusWithPhotos = scanRunning
    ? (scanState?.skus_with_photos ?? 0)
    : (latestScan?.skus_with_photos ?? 0);
  const skusWithoutPhotos = scanRunning
    ? (scanState?.skus_without_photos ?? 0)
    : (latestScan?.skus_without_photos ?? 0);
  const exportRunning = Boolean(exportState?.running);
  const exportReady = exportState?.phase === "done" && Boolean(exportState?.file_name);

  return (
    <div className="space-y-6 max-w-6xl">
      {/* Cabeçalho simples */}
      <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight flex items-center gap-2.5 text-zinc-900">
            <ImageOff className="h-6 w-6 text-[#EE7B22]" />
            Limpeza de Imagens Repetidas
          </h1>
          <p className="text-sm text-zinc-600 mt-1">
            Exporta primeiro as fotos dos produtos pai e simples, depois prepara a limpeza das fotos das variações e das
            cópias repetidas dos produtos simples.
          </p>
        </div>

        <div className={`inline-flex items-center gap-2 text-xs font-medium rounded-md px-3 py-2 border shrink-0 ${
          blingApiConnected === false
            ? "bg-rose-50 text-rose-800 border-rose-200"
            : "bg-emerald-50 text-emerald-800 border-emerald-200"
        }`}>
          <Plug className="h-4 w-4 shrink-0" />
          <span>
            {blingApiConnected === null
              ? "Verificando API Bling..."
              : blingApiConnected
                ? "API Bling conectada"
                : "API Bling desconectada"}
          </span>
        </div>
      </div>

      {/* PASSO 1 */}
      <div className="bg-white border border-border rounded-lg p-5 shadow-sm space-y-4">
        <div className="flex items-center justify-between gap-2">
          <div>
            <div className="text-xs font-bold uppercase tracking-wider text-[#B94F0A]">Passo 1</div>
            <h2 className="text-lg font-semibold text-zinc-900">Analisar imagens repetidas (via API do Bling)</h2>
          </div>
          {scanRunning && (
            <span className="inline-flex items-center gap-1.5 text-xs font-medium px-2.5 py-1 rounded-full bg-amber-50 text-amber-800 border border-amber-200">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {scanState?.phase === "listing"
                ? `Listando pág. ${scanState?.pages_listed || 1} (${scanTotal} encontrados)`
                : `Analisando ${scanDone}/${scanTotal || "?"} (${scanPct}%)`}
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">O que analisar</label>
            <select
              value={scope}
              onChange={(e) => setScope(e.target.value)}
              disabled={scanRunning}
              className="w-full h-10 rounded-md border border-zinc-300 bg-white px-2.5 text-sm"
            >
              <option value="all">Catálogo Completo (pais e simples)</option>
              <option value="variations">Somente Produtos com Variações</option>
            </select>
          </div>

          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">Quantidade</label>
            <select
              value={maxProducts}
              onChange={(e) => setMaxProducts(Number(e.target.value))}
              disabled={scanRunning}
              className="w-full h-10 rounded-md border border-zinc-300 bg-white px-2.5 text-sm"
            >
              <option value={50}>Até 50 produtos (rápido)</option>
              <option value={200}>Até 200 produtos</option>
              <option value={500}>Até 500 produtos</option>
              <option value={0}>Catálogo completo</option>
            </select>
          </div>

          <div>
            <label className="block text-xs font-medium text-zinc-600 mb-1">SKU específico (opcional)</label>
            <input
              type="text"
              value={skuFilter}
              onChange={(e) => setSkuFilter(e.target.value)}
              disabled={scanRunning}
              placeholder="Deixe vazio ou digite um SKU"
              className="w-full h-10 rounded-md border border-zinc-300 px-2.5 text-sm"
            />
          </div>

          <div className="flex items-end">
            {!scanRunning ? (
              <button
                onClick={startScan}
                className="w-full h-10 inline-flex items-center justify-center gap-2 rounded-md bg-[#EE7B22] hover:bg-[#d96c18] text-white text-sm font-semibold px-4 transition-colors"
              >
                <Play className="h-4 w-4" />
                1. Analisar Agora
              </button>
            ) : (
              <button
                onClick={stopScan}
                className="w-full h-10 inline-flex items-center justify-center gap-2 rounded-md bg-rose-600 hover:bg-rose-700 text-white text-sm font-semibold px-4"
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
            <strong>Garantia:</strong> a exportação inclui somente o produto pai e os produtos simples. As fotos das
            variações não entram no arquivo; na limpeza estrutural elas serão removidas para que você cadastre depois
            somente as específicas que precisar.
          </span>
        </div>

        {scanState?.error && (
          <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded p-2.5 flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>Erro na análise: {scanState.error}</span>
          </div>
        )}

        {/* Barra de progresso e log ao vivo */}
        {scanState && scanState.phase !== "idle" && (
          <div className="border border-zinc-200 rounded-md p-3.5 bg-zinc-50/70 space-y-2">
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
                  <span>Listando catálogo na API Bling (página {scanState.pages_listed || 1} · {scanTotal} encontrados)...</span>
                )}
                {scanState.phase === "analyzing" && (
                  <span>
                    Verificando {scanDone} de {scanTotal} produtos ({scanPct}%)
                    {scanState.current_sku ? ` · ${scanState.current_sku}` : ""}
                  </span>
                )}
                {scanState.phase === "done" && (
                  <span className="text-emerald-800">
                    Análise pronta: {scanDone} produto(s) verificados · {scanState.duplicates_found || 0} repetida(s) encontrada(s).
                  </span>
                )}
                {scanState.phase === "stopped" && (
                  <span className="text-amber-800">Análise parada ({scanDone} produto(s) verificados).</span>
                )}
              </div>
              {scanState.phase === "analyzing" && <span className="font-mono text-zinc-600">{scanPct}%</span>}
            </div>

            {scanRunning && (
              <div className="w-full h-2 bg-zinc-200 rounded-full overflow-hidden">
                <div
                  className={`h-full bg-[#EE7B22] rounded-full transition-all duration-300 ${
                    scanState.phase === "listing" ? "w-1/3 animate-pulse" : ""
                  }`}
                  style={scanState.phase === "analyzing" ? { width: `${Math.max(4, scanPct)}%` } : undefined}
                />
              </div>
            )}

            {(scanState.recent_logs || []).length > 0 && (
              <div className="bg-zinc-900 text-zinc-100 rounded p-2.5 font-mono text-[11px] max-h-32 overflow-y-auto space-y-0.5">
                {scanState.recent_logs.map((line, i) => (
                  <div key={i}>{line}</div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* EXPORTAÇÃO AUTOMÁTICA */}
      <div className="bg-white border border-blue-200 rounded-lg p-5 shadow-sm space-y-3">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
          <div>
            <div className="text-xs font-bold uppercase tracking-wider text-blue-700">Exportação automática</div>
            <h2 className="text-lg font-semibold text-zinc-900">Imagens do pai e dos produtos simples</h2>
            <p className="text-xs text-zinc-600 mt-0.5">
              Ao concluir uma análise de <strong>Catálogo Completo</strong>, o robô baixa automaticamente as imagens do
              Bling em um ZIP organizado por SKU. As variações ficam fora do arquivo.
            </p>
          </div>
          {exportReady && (
            <a
              href="/api/bling/image-cleaner/export/download"
              className="h-10 inline-flex items-center justify-center gap-2 rounded-md bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold px-4"
            >
              <Download className="h-4 w-4" /> Baixar imagens
            </a>
          )}
        </div>
        <div className="text-xs text-zinc-700 bg-blue-50 border border-blue-100 rounded-md px-3 py-2">
          {exportRunning
            ? `Exportando ${exportState?.processed_products || 0}/${exportState?.total_products || "?"} produtos · ${exportState?.images_downloaded || 0} imagens baixadas...`
            : exportReady
              ? `${exportState.images_downloaded || 0} imagens prontas. Extraia a pasta BANCO_DE_IMAGENS_BLING em D:\\Meu Drive\\Jonh\\BANCO DE IMAGENS BLING.`
              : "A exportação será iniciada automaticamente quando a análise completa terminar."}
        </div>
      </div>

      {/* Cards de Resumo */}
      {(latestScan || scanState?.products_scanned > 0) && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <div className="bg-white border border-border rounded-lg p-4">
            <div className="text-xs text-zinc-500 uppercase font-medium">SKUs Verificados</div>
            <div className="text-2xl font-bold text-zinc-900 mt-1">{skusChecked}</div>
            <div className="text-xs text-zinc-500 mt-0.5">
              em {scanRunning ? scanState?.products_scanned : (latestScan?.products_scanned ?? 0)} produtos
            </div>
          </div>

          <div className={`bg-white border rounded-lg p-4 ${skusWithoutPhotos > 0 ? "border-amber-300" : "border-emerald-200"}`}>
            <div className="text-xs text-zinc-500 uppercase font-medium">SKUs com Foto</div>
            <div className="text-2xl font-bold text-emerald-700 mt-1">
              {skusWithPhotos}
              <span className="text-sm font-normal text-zinc-500">/{skusChecked}</span>
            </div>
            <div className={`text-xs mt-0.5 font-medium ${skusWithoutPhotos > 0 ? "text-amber-700" : "text-emerald-700"}`}>
              {skusWithoutPhotos > 0 ? `${skusWithoutPhotos} SKU(s) sem foto no Bling` : "Todos os SKUs têm foto"}
            </div>
          </div>

          <div className="bg-white border border-rose-200 rounded-lg p-4">
            <div className="text-xs text-rose-600 uppercase font-medium">Repetidas a Apagar</div>
            <div className="text-2xl font-bold text-rose-700 mt-1">{totalDuplicates}</div>
            <div className="text-xs text-rose-600 mt-0.5">
              em {scanRunning ? scanState?.affected_products : (latestScan?.affected_products_count ?? 0)} produto(s)
            </div>
          </div>

          <div className="bg-white border border-emerald-200 rounded-lg p-4">
            <div className="text-xs text-emerald-700 uppercase font-medium">Fotos Únicas Protegidas</div>
            <div className="text-2xl font-bold text-emerald-700 mt-1">
              {scanRunning ? scanState?.protected_count : (latestScan?.total_protected ?? 0)}
            </div>
            <div className="text-xs text-emerald-700 mt-0.5">Mantidas intactas</div>
          </div>
        </div>
      )}

      {/* PASSO 2: Limpeza Direta pelo ID Exato (Sem senha / sem 2FA) */}
      <div className="bg-white border border-border rounded-lg p-5 shadow-sm space-y-4">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
          <div>
            <div className="text-xs font-bold uppercase tracking-wider text-emerald-700">Passo 2 · Sem Senha e Sem 2FA</div>
            <h2 className="text-lg font-semibold text-zinc-900">Limpar variações e repetidas dos produtos simples</h2>
            <p className="text-xs text-zinc-600 mt-0.5">
              Depois de baixar o arquivo, gere um comando seguro: ele remove todas as imagens das variações e somente
              as repetidas dentro de produtos simples. As imagens dos pais ficam protegidas.
            </p>
          </div>
        </div>

        <div className="bg-zinc-50 border border-zinc-200 rounded-lg p-4 space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={() => generateAndCopyScript("structure")}
              disabled={generatingScript || !latestScan?.complete || !latestScan?.structure_target_count}
              className="h-10 inline-flex items-center gap-2 rounded-md bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white text-sm font-semibold px-5 transition-colors"
            >
              {generatingScript ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : copied ? (
                <Check className="h-4 w-4" />
              ) : (
                <Copy className="h-4 w-4" />
              )}
              {copied
                ? "Comando Copiado!"
                : `2. Copiar Comando de Limpeza (${latestScan?.structure_target_count ?? 0} imagens)`}
            </button>

            <a
              href={BLING_FILES_MANAGER_URL}
              target="_blank"
              rel="noreferrer"
              className="h-10 inline-flex items-center gap-2 rounded-md border border-zinc-300 bg-white hover:bg-zinc-100 text-zinc-800 text-sm font-medium px-4"
            >
              <ExternalLink className="h-4 w-4 text-[#EE7B22]" />
              Abrir Gerenciador de Arquivos do Bling
            </a>

            <div className="flex items-center gap-2 ml-auto text-xs text-zinc-600">
              <span>Lote máx.:</span>
              <input
                type="number"
                min={10}
                max={2000}
                value={maxDeletes}
                onChange={(e) => {
                  setMaxDeletes(Number(e.target.value));
                  setScriptData(null);
                }}
                className="w-20 h-8 rounded border border-zinc-300 bg-white px-2 text-xs text-center"
              />
            </div>
          </div>

          <ol className="text-xs text-zinc-700 space-y-1 list-decimal list-inside pt-1">
            <li>Clique em <strong>Copiar Comando de Limpeza</strong> acima (contém somente os IDs numéricos das fotos repetidas).</li>
            <li>Clique em <strong>Abrir Gerenciador de Arquivos do Bling</strong> (na sua conta já logada).</li>
            <li>Na aba do Bling, aperte <kbd className="px-1.5 py-0.5 bg-white border border-zinc-300 rounded font-mono text-[11px]">F12</kbd> → clique em <strong>Console</strong> → cole (<kbd className="px-1.5 py-0.5 bg-white border border-zinc-300 rounded font-mono text-[11px]">Ctrl+V</kbd>) e aperte <kbd className="px-1.5 py-0.5 bg-white border border-zinc-300 rounded font-mono text-[11px]">Enter</kbd>. Uma caixinha no canto da tela do Bling mostra o progresso até terminar.</li>
          </ol>

          {scriptData?.script && (
            <div className="space-y-1.5 pt-1">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-emerald-800">
                  Pronto: {scriptData.count} foto(s) repetida(s) em {scriptData.skus_count} SKU(s)
                  {scriptData.sample_skus?.length ? ` (${scriptData.sample_skus.slice(0, 5).join(", ")}${scriptData.skus_count > 5 ? "..." : ""})` : ""}
                </span>
                <button
                  type="button"
                  onClick={() => copyText(scriptData.script)}
                  className="text-emerald-700 hover:underline font-medium"
                >
                  Copiar novamente
                </button>
              </div>
              <textarea
                readOnly
                value={scriptData.script}
                onFocus={(e) => e.target.select()}
                rows={4}
                className="w-full font-mono text-[11px] bg-zinc-900 text-zinc-100 rounded p-2.5 border border-zinc-700"
              />
            </div>
          )}
        </div>

        {/* Tabela de Resultados */}
        <div className="space-y-2 pt-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex rounded-md border border-zinc-200 p-0.5 bg-zinc-50">
              <button
                type="button"
                onClick={() => {
                  setResultsView("duplicates");
                  loadResults(latestScan?.scan_id, searchResults, "duplicates");
                }}
                className={`px-3 py-1.5 text-xs font-medium rounded-sm ${
                  resultsView === "duplicates" ? "bg-white text-[#B94F0A] shadow-sm" : "text-zinc-600"
                }`}
              >
                Com Fotos Repetidas ({latestScan?.affected_products_count ?? 0})
              </button>
              <button
                type="button"
                onClick={() => {
                  setResultsView("missing");
                  loadResults(latestScan?.scan_id, searchResults, "missing");
                }}
                className={`px-3 py-1.5 text-xs font-medium rounded-sm ${
                  resultsView === "missing" ? "bg-white text-amber-700 shadow-sm" : "text-zinc-600"
                }`}
              >
                SKUs sem Foto ({latestScan?.missing_photo_products_count ?? 0})
              </button>
            </div>

            <div className="flex items-center gap-2 flex-1 justify-end">
              <div className="relative max-w-xs w-full">
                <Search className="h-4 w-4 text-zinc-400 absolute left-2.5 top-2.5" />
                <input
                  type="text"
                  value={searchResults}
                  onChange={(e) => {
                    setSearchResults(e.target.value);
                    loadResults(latestScan?.scan_id, e.target.value, resultsView);
                  }}
                  placeholder="Filtrar por SKU ou produto..."
                  className="w-full h-9 pl-8 pr-3 rounded-md border border-zinc-300 text-sm"
                />
              </div>
              <button
                type="button"
                onClick={() => loadResults(latestScan?.scan_id, searchResults, resultsView)}
                className="h-9 px-3 rounded-md border border-zinc-300 text-xs font-medium text-zinc-700 hover:bg-zinc-50 inline-flex items-center gap-1.5"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Atualizar
              </button>
            </div>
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
                  <th className="p-2.5 text-center">Antes → Depois</th>
                  <th className="p-2.5 text-center">Repetidas</th>
                  <th className="p-2.5 text-left">Detalhe por SKU</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100">
                {results.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="p-6 text-center text-zinc-500 text-xs">
                      {latestScan
                        ? (resultsView === "missing"
                          ? "Todos os SKUs (pai e variações) analisados possuem foto cadastrada no Bling."
                          : "Nenhuma imagem repetida dentro do mesmo SKU foi encontrada nesta análise.")
                        : "Clique em '1. Analisar Agora' no Passo 1 para verificar seus produtos."}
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
                                  <span className="text-amber-700 font-medium">SEM FOTO (0 fotos)</span>
                                ) : (
                                  <span>({g.total} → {g.kept} mantidas, -{g.duplicates} repetidas)</span>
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
              Mostrando {results.length} de {resultsMeta.total} produtos.
            </div>
          )}
        </div>

        {/* Opção avançada recolhida (não polui a tela) */}
        <div className="pt-2 border-t border-zinc-100">
          <button
            type="button"
            onClick={() => setShowAdvanced((v) => !v)}
            className="text-xs text-zinc-500 hover:text-zinc-800 inline-flex items-center gap-1"
          >
            <ChevronDown className={`h-3.5 w-3.5 transition-transform ${showAdvanced ? "rotate-180" : ""}`} />
            Opção avançada: executar pelo servidor com login web (somente se sua conta não usar 2FA/captcha)
          </button>

          {showAdvanced && (
            <div className="mt-3 bg-zinc-50 border border-zinc-200 rounded-md p-3 space-y-3">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                <input
                  type="text"
                  value={blingUser}
                  onChange={(e) => setBlingUser(e.target.value)}
                  placeholder="E-mail ou usuário Bling"
                  className="h-9 rounded-md border border-zinc-300 bg-white px-2.5 text-xs"
                />
                <input
                  type="password"
                  value={blingPass}
                  onChange={(e) => setBlingPass(e.target.value)}
                  placeholder="Senha Bling"
                  className="h-9 rounded-md border border-zinc-300 bg-white px-2.5 text-xs"
                />
                <button
                  type="button"
                  onClick={triggerServerSurgical}
                  disabled={cleanupRunning || !latestScan?.total_duplicates}
                  className="h-9 inline-flex items-center justify-center gap-1.5 rounded-md bg-rose-600 hover:bg-rose-700 disabled:opacity-50 text-white text-xs font-medium px-3"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  {cleanupRunning ? "Apagando no servidor..." : "Apagar pelo Servidor"}
                </button>
              </div>
              {cleanupState?.error && (
                <div className="text-xs text-rose-700">{cleanupState.error}</div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
