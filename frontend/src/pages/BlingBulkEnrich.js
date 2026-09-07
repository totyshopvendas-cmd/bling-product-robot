import { useEffect, useState, useCallback, useRef } from "react";
import { api } from "@/lib/api";
import { logger } from "@/lib/logger";
import {
  Layers, RefreshCw, Sparkles, Square, Search, CheckCircle2,
  AlertTriangle, Loader2, ChevronLeft, ChevronRight, Store,
} from "lucide-react";
import { toast } from "sonner";
import { OrderPicker } from "@/components/OrderPicker";

const PAGE_SIZE = 50;
const JOB_POLL_MS = 2500;

const FILTROS = [
  { value: "recent", label: "Últimos 50" },
  { value: "not_enriched", label: "Não enriquecidos" },
  { value: "enriched", label: "Já enriquecidos" },
  { value: "all", label: "Todos" },
];

export default function BlingBulkEnrichPage() {
  const [filtro, setFiltro] = useState("recent");
  const [busca, setBusca] = useState("");
  const [buscaInput, setBuscaInput] = useState("");
  const [pagina, setPagina] = useState(1);
  const [items, setItems] = useState([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState(new Set());
  const [job, setJob] = useState(null);
  const [enrichAllOpen, setEnrichAllOpen] = useState(false);
  const [maxItems, setMaxItems] = useState(200);
  const [loadError, setLoadError] = useState(null);
  const [jdStatus, setJdStatus] = useState(null);
  const [multiAllOpen, setMultiAllOpen] = useState(false);
  const [multiMax, setMultiMax] = useState(500);
  const [order, setOrder] = useState("asc");
  const pollRef = useRef(null);

  const fetchJdStatus = useCallback(async () => {
    try {
      const { data } = await api.get("/johndrop/products/status");
      setJdStatus(data);
    } catch (err) {
      logger.error("johndrop ids status:", err);
    }
  }, []);

  const refreshJdIds = async () => {
    try {
      const { data } = await api.post("/johndrop/products/refresh");
      toast.message(data.started ? "Lendo 'Meus Produtos' na JohnDrop… (1-2 min)" : "Atualização já em andamento");
      setJdStatus(data);
    } catch (err) {
      toast.error(err?.response?.data?.detail || err.message);
    }
  };

  const startMultistore = async (payload) => {
    try {
      const { data } = await api.post("/bling/enrich-bulk", { ...payload, mode: "supplier_stores", order });
      toast.success(`Fornecedor + Multiloja: ${data.total} produtos na fila`);
      setMultiAllOpen(false);
      fetchJob();
    } catch (err) {
      toast.error(err?.response?.data?.detail || err.message);
    }
  };

  const loadProducts = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      if (filtro === "recent") {
        const { data } = await api.get("/bling/recent-skus", { params: { limit: 50 } });
        const mapped = (data.items || []).map((p) => ({
          id: p.product_id,
          codigo: p.sku,
          nome: p.nome,
          marca: p.marca || "",
          enriched: !!p.enriched,
          bling_found: !!p.bling_found,
          queue_status: p.queue_status,
          registered_at: p.registered_at,
          situacao: p.situacao,
        }));
        setItems(mapped);
        setHasMore(false);
        setSelected(new Set());
      } else {
        const { data } = await api.get("/bling/products-with-status", {
          params: { pagina, limite: PAGE_SIZE, filtro, busca },
        });
        setItems(data.items || []);
        setHasMore(Boolean(data.has_more));
        setSelected(new Set());
      }
    } catch (err) {
      logger.error("list bling products:", err);
      const msg = err?.response?.data?.detail || err?.message || "Falha ao listar produtos do Bling";
      setLoadError(msg);
      setItems([]);
      toast.error(msg);
    } finally {
      setLoading(false);
    }
  }, [pagina, filtro, busca]);

  useEffect(() => { loadProducts(); }, [loadProducts]);

  const fetchJob = useCallback(async () => {
    try {
      const { data } = await api.get("/bling/bulk-job");
      setJob(data);
      return data;
    } catch (err) {
      logger.error("job poll:", err);
      return null;
    }
  }, []);

  useEffect(() => {
    fetchJob();
    fetchJdStatus();
    pollRef.current = setInterval(() => { fetchJob(); fetchJdStatus(); }, JOB_POLL_MS);
    return () => clearInterval(pollRef.current);
  }, [fetchJob, fetchJdStatus]);

  const refreshJob = fetchJob;

  const toggleOne = (id) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  };

  const toggleAllPage = () => {
    setSelected((prev) => {
      const allIds = items.filter((i) => i.id).map((i) => i.id);
      const allSelected = allIds.length > 0 && allIds.every((id) => prev.has(id));
      const next = new Set(prev);
      if (allSelected) allIds.forEach((id) => next.delete(id));
      else allIds.forEach((id) => next.add(id));
      return next;
    });
  };

  const startSelected = async () => {
    const ids = Array.from(selected);
    if (ids.length === 0) {
      toast.error("Selecione ao menos 1 produto");
      return;
    }
    try {
      const { data } = await api.post("/bling/enrich-bulk", { product_ids: ids, order });
      toast.success(`Lote iniciado: ${data.total} produtos`);
      refreshJob();
    } catch (err) {
      toast.error(err?.response?.data?.detail || err.message);
    }
  };

  const startEnrichAll = async () => {
    try {
      const { data } = await api.post("/bling/enrich-bulk", {
        enrich_all_not_enriched: true,
        max_items: maxItems,
        order,
      });
      toast.success(order === "desc"
        ? "Varredura iniciada — buscando os pendentes mais novos primeiro"
        : "Varredura iniciada — buscando os pendentes mais antigos primeiro");
      setEnrichAllOpen(false);
      refreshJob();
    } catch (err) {
      toast.error(err?.response?.data?.detail || err.message);
    }
  };

  const stopJob = async () => {
    try {
      await api.post("/bling/bulk-job/stop");
      toast.message("Sinal de parada enviado");
      refreshJob();
    } catch (err) {
      toast.error(err.message);
    }
  };

  const running = job?.state === "running";
  const pct = job && job.total > 0 ? Math.round((job.completed / job.total) * 100) : 0;

  return (
    <div className="space-y-6">
      <div>
        <div className="label-overline mb-1">Bling ERP</div>
        <h1 className="font-display text-3xl font-bold tracking-tighter">
          Enriquecimento em Lote
        </h1>
        <p className="text-sm text-muted-foreground mt-1 max-w-3xl">
          Aba <strong>Últimos 50</strong> mostra os SKUs mais recentes cadastrados pelo robô da JohnDrop
          (selecione apenas os que precisam ser revisados). Os demais filtros varrem todo o catálogo
          Bling na ordem que você escolher (<strong>antigo → novo</strong> ou <strong>novo → antigo</strong>). Cada produto sai
          <strong> completo</strong>: descrição, bullets, marca, categoria, variações com códigos, ID JohnDrop,
          fornecedor JONH VARIEDADES e as 4 lojas (Loja Virtual, Amazon, Kwai, Shopee). Produtos que já têm
          descrição pronta <strong>não gastam IA</strong> — só completam o que falta. Se o servidor reiniciar,
          o lote <strong>continua sozinho</strong> de onde parou.
        </p>
      </div>

      {/* Job progress */}
      {job && job.state !== "idle" && (
        <div
          data-testid="bulk-job-card"
          className={`border ${running ? "border-[#EE7B22]" : "border-border"} bg-white p-5`}
        >
          <div className="flex items-center justify-between mb-3">
            <div className="flex items-center gap-2">
              {running ? (
                <Loader2 className="h-4 w-4 text-[#EE7B22] animate-spin" />
              ) : job.state === "done" ? (
                <CheckCircle2 className="h-4 w-4 text-emerald-600" />
              ) : (
                <AlertTriangle className="h-4 w-4 text-amber-600" />
              )}
              <span className="label-overline">
                {job.mode === "supplier_stores" ? "Fornecedor + Multiloja" : "Enriquecimento"} · {job.phase === "collecting" ? "coletando" : job.state}{" "}— {job.completed}/{job.total} ({pct}%)
                {job.order === "desc" ? " · novo → antigo" : " · antigo → novo"}
                {job.resumed ? " · retomado" : ""}
              </span>
            </div>
            {running && (
              <button
                data-testid="stop-bulk-job"
                onClick={stopJob}
                className="text-xs inline-flex items-center gap-1.5 border border-border px-3 py-1.5 hover:bg-zinc-50"
              >
                <Square className="h-3.5 w-3.5" /> Parar
              </button>
            )}
          </div>
          <div className="w-full h-2 bg-zinc-100 rounded-sm overflow-hidden mb-3">
            <div
              className="h-full bg-[#EE7B22] transition-all"
              style={{ width: `${pct}%` }}
            />
          </div>
          <div className="flex flex-wrap gap-4 text-xs text-zinc-700">
            <span><strong className="text-emerald-700">{job.success}</strong> sucesso</span>
            <span><strong className="text-rose-700">{job.errors}</strong> erros</span>
            <span><strong className="text-zinc-500">{job.skipped}</strong> pulados</span>
            {job.note && <span className="text-zinc-500">{job.note}</span>}
            {running && job.current_sku && (
              <span className="text-[#EE7B22] font-mono">→ {job.current_sku}</span>
            )}
          </div>
          {job.items?.length > 0 && (
            <ul data-testid="bulk-job-items" className="mt-3 border-t border-border pt-2 space-y-1 max-h-40 overflow-y-auto">
              {job.items.slice(-8).reverse().map((it) => (
                <li key={`${it.product_id}-${it.status}`} className="text-xs flex gap-2">
                  <span className={it.status === "success" ? "text-emerald-700" : "text-rose-700"}>●</span>
                  <span className="font-mono">{it.sku}</span>
                  <span className="text-zinc-600 truncate" title={it.message}>{it.message}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* JohnDrop IDs cache */}
      <div
        data-testid="johndrop-ids-card"
        className="border border-border bg-white p-4 flex flex-wrap items-center justify-between gap-3"
      >
        <div className="text-sm">
          <div className="label-overline mb-1">IDs JohnDrop · "Meus Produtos"</div>
          <span data-testid="johndrop-ids-total" className="font-semibold">{jdStatus?.total ?? "—"}</span>{" "}
          <span className="text-zinc-600">SKUs com ID</span>
          {jdStatus?.last_refresh_at && (
            <span className="text-xs text-muted-foreground ml-2">
              · atualizado {new Date(jdStatus.last_refresh_at).toLocaleString("pt-BR")}
            </span>
          )}
          {jdStatus?.pending_without_id > 0 && (
            <span data-testid="johndrop-ids-pending" className="text-xs text-amber-700 ml-2">
              · {jdStatus.pending_without_id} produto(s) aguardando ID (completados automaticamente na próxima leitura)
            </span>
          )}
          {jdStatus?.last_error && (
            <span data-testid="johndrop-ids-error" className="text-xs text-rose-700 ml-2">· erro: {jdStatus.last_error}</span>
          )}
          <p className="text-xs text-muted-foreground mt-1">
            Esse ID vai para a aba <strong>Fornecedor</strong> (JONH VARIEDADES) e para o campo{" "}
            <strong>ID do Fornecedor</strong> em Loja Virtual, Amazon, Kwai e Shopee, com todas as categorias marcadas.
          </p>
        </div>
        <button
          data-testid="refresh-johndrop-ids"
          onClick={refreshJdIds}
          disabled={jdStatus?.running}
          className="text-xs inline-flex items-center gap-1.5 border border-border px-3 py-2 hover:bg-zinc-50 disabled:opacity-40"
        >
          {jdStatus?.running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          {jdStatus?.running ? "Lendo JohnDrop…" : "Atualizar IDs"}
        </button>
      </div>

      {/* Filters */}
      <div className="border border-border bg-white p-4 flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <span className="label-overline">Filtro</span>
          <div className="flex gap-1">
            {FILTROS.map((f) => (
              <button
                key={f.value}
                data-testid={`filter-${f.value}`}
                onClick={() => { setFiltro(f.value); setPagina(1); }}
                className={`text-xs px-3 py-1.5 border ${
                  filtro === f.value
                    ? "bg-[#EE7B22] text-white border-[#EE7B22]"
                    : "border-border bg-white hover:bg-zinc-50"
                }`}
              >
                {f.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-col gap-1 flex-1 min-w-[200px]">
          <span className="label-overline">Buscar</span>
          <div className="flex gap-2">
            <input
              data-testid="bulk-search"
              value={buscaInput}
              onChange={(e) => setBuscaInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") { setBusca(buscaInput); setPagina(1); }
              }}
              placeholder="Nome ou SKU"
              className="text-sm border border-border rounded-sm px-3 py-2 flex-1 focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
            />
            <button
              data-testid="bulk-search-btn"
              onClick={() => { setBusca(buscaInput); setPagina(1); }}
              className="text-xs inline-flex items-center gap-1.5 border border-border px-3 hover:bg-zinc-50"
            >
              <Search className="h-3.5 w-3.5" /> Buscar
            </button>
          </div>
        </div>

        <button
          data-testid="bulk-refresh"
          onClick={loadProducts}
          className="text-xs inline-flex items-center gap-1.5 border border-border px-3 py-2 hover:bg-zinc-50"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Atualizar
        </button>
      </div>

      {/* Actions */}
      <div className="flex flex-wrap items-center gap-3">
        <button
          data-testid="enrich-selected"
          onClick={startSelected}
          disabled={running || selected.size === 0}
          className="bg-[#EE7B22] text-white text-sm font-medium px-4 py-2 rounded-sm hover:bg-[#C9651A] disabled:opacity-40 inline-flex items-center gap-2"
        >
          <Sparkles className="h-4 w-4" />
          Enriquecer selecionados ({selected.size})
        </button>

        <button
          data-testid="enrich-all-open"
          onClick={() => setEnrichAllOpen(true)}
          disabled={running}
          className="bg-zinc-900 text-white text-sm font-medium px-4 py-2 rounded-sm hover:bg-zinc-700 disabled:opacity-40 inline-flex items-center gap-2"
        >
          <Layers className="h-4 w-4" />
          Revisar todos pendentes (antigo → novo ou novo → antigo)
        </button>

        <button
          data-testid="multistore-selected"
          onClick={() => startMultistore({ product_ids: Array.from(selected) })}
          disabled={running || selected.size === 0}
          className="border border-emerald-600 text-emerald-700 text-sm font-medium px-4 py-2 rounded-sm hover:bg-emerald-50 disabled:opacity-40 inline-flex items-center gap-2"
        >
          <Store className="h-4 w-4" />
          Fornecedor + Multiloja ({selected.size})
        </button>

        <button
          data-testid="multistore-all-open"
          onClick={() => setMultiAllOpen(true)}
          disabled={running}
          className="border border-emerald-600 text-emerald-700 text-sm font-medium px-4 py-2 rounded-sm hover:bg-emerald-50 disabled:opacity-40 inline-flex items-center gap-2"
        >
          <Store className="h-4 w-4" />
          Fornecedor + Multiloja em todos
        </button>

        <span className="text-xs text-muted-foreground">
          {items.length} produtos nesta página
          {selected.size > 0 ? ` · ${selected.size} selecionados` : ""}
        </span>
      </div>

      {/* Table */}
      <div className="border border-border bg-white">
        {loadError && (
          <div
            data-testid="bulk-load-error"
            className="px-4 py-2 border-b border-rose-200 bg-rose-50 text-xs text-rose-800"
          >
            <strong>Erro ao carregar:</strong> {loadError}
          </div>
        )}
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-zinc-50 border-b border-border text-zinc-600">
              <tr>
                <th className="px-3 py-2 text-left w-10">
                  <input
                    data-testid="select-all-page"
                    type="checkbox"
                    checked={
                      items.filter((i) => i.id).length > 0 &&
                      items.filter((i) => i.id).every((i) => selected.has(i.id))
                    }
                    onChange={toggleAllPage}
                  />
                </th>
                <th className="px-3 py-2 text-left">SKU</th>
                <th className="px-3 py-2 text-left">Nome</th>
                <th className="px-3 py-2 text-left">Marca</th>
                <th className="px-3 py-2 text-left">Status</th>
                <th className="px-3 py-2 text-left">Pendência</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border" data-testid="bulk-products-table">
              {loading ? (
                <tr><td colSpan={6} className="px-3 py-8 text-center text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin inline mr-2" /> Carregando…
                </td></tr>
              ) : items.length === 0 ? (
                <tr><td colSpan={6} className="px-3 py-8 text-center text-muted-foreground">
                  Nenhum produto encontrado neste filtro.
                </td></tr>
              ) : (
                items.map((p) => (
                  <tr key={p.id || p.codigo} className={selected.has(p.id) ? "bg-orange-50" : ""}>
                    <td className="px-3 py-2">
                      <input
                        data-testid={`select-${p.id || p.codigo}`}
                        type="checkbox"
                        checked={selected.has(p.id)}
                        disabled={!p.id}
                        title={!p.id ? "Produto ainda não chegou ao Bling — aguarde sync" : ""}
                        onChange={() => p.id && toggleOne(p.id)}
                      />
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">{p.codigo || "—"}</td>
                    <td className="px-3 py-2 truncate max-w-[400px]" title={p.nome}>{p.nome}</td>
                    <td className="px-3 py-2 text-xs">{p.marca || "—"}</td>
                    <td className="px-3 py-2">
                      {p.bling_found === false ? (
                        <span className="inline-flex items-center gap-1 text-xs px-2 py-0.5 border border-zinc-300 bg-zinc-50 text-zinc-700">
                          <Loader2 className="h-3 w-3 animate-spin" /> Aguardando Bling
                        </span>
                      ) : p.enriched ? (
                        <span className="inline-flex items-center gap-1 text-xs px-2 py-0.5 border border-emerald-300 bg-emerald-50 text-emerald-800">
                          <CheckCircle2 className="h-3 w-3" /> Completo
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 text-xs px-2 py-0.5 border border-amber-300 bg-amber-50 text-amber-800">
                          <AlertTriangle className="h-3 w-3" /> Pendente
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-xs text-zinc-600">
                      {p.enriched ? "—" : (p.pending_reason || "revisar")}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        {filtro !== "recent" && (
          <div className="px-4 py-3 border-t border-border flex items-center justify-between">
            <button
              data-testid="prev-page"
              onClick={() => setPagina((p) => Math.max(1, p - 1))}
              disabled={pagina === 1 || loading}
              className="text-xs inline-flex items-center gap-1.5 border border-border px-3 py-1.5 hover:bg-zinc-50 disabled:opacity-40"
            >
              <ChevronLeft className="h-3.5 w-3.5" /> Anterior
            </button>
            <span className="text-xs text-muted-foreground">Página {pagina}</span>
            <button
              data-testid="next-page"
              onClick={() => setPagina((p) => p + 1)}
              disabled={!hasMore || loading}
              className="text-xs inline-flex items-center gap-1.5 border border-border px-3 py-1.5 hover:bg-zinc-50 disabled:opacity-40"
            >
              Próxima <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Modal: fornecedor + multiloja em todos */}
      {multiAllOpen && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
          <div data-testid="multistore-all-modal" className="bg-white border border-border rounded-sm max-w-md w-full p-6 space-y-4">
            <h2 className="font-display text-xl font-bold">Fornecedor + Multiloja em TODOS</h2>
            <p className="text-sm text-zinc-600">
              Sem uso de IA. Para cada produto ativo do Bling: vincula o fornecedor JONH VARIEDADES
              com o ID da JohnDrop e configura Loja Virtual, Amazon, Kwai e Shopee (ID do fornecedor
              + todas as categorias). Produtos já corretos são apenas conferidos.
            </p>
            <OrderPicker value={order} onChange={setOrder} idPrefix="multistore-order" />
            <div className="flex flex-col gap-1">
              <span className="label-overline">Limite máximo de produtos</span>
              <input
                data-testid="multistore-max-items"
                type="number"
                min={1}
                max={5000}
                value={multiMax}
                onChange={(e) => setMultiMax(Number(e.target.value) || 500)}
                className="text-sm border border-border rounded-sm px-3 py-2 focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
              />
            </div>
            <div className="flex gap-2 justify-end">
              <button
                data-testid="multistore-all-cancel"
                onClick={() => setMultiAllOpen(false)}
                className="text-sm px-4 py-2 border border-border hover:bg-zinc-50"
              >
                Cancelar
              </button>
              <button
                data-testid="confirm-multistore-all"
                onClick={() => startMultistore({ all_products: true, max_items: multiMax })}
                className="text-sm px-4 py-2 bg-emerald-600 text-white hover:bg-emerald-700"
              >
                Iniciar
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modal: enrich all */}
      {enrichAllOpen && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
          <div className="bg-white border border-border rounded-sm max-w-md w-full p-6 space-y-4">
            <h2 className="font-display text-xl font-bold">Enriquecer TODOS os pendentes</h2>
            <p className="text-sm text-zinc-600">
              O sistema vai varrer seu catálogo Bling na ordem escolhida, encontrar os produtos pendentes
              (falta conteúdo, ID JohnDrop, fornecedor ou lojas) e completar cada um. A IA só é usada
              quando o produto ainda não tem descrição/bullets (~3 chamadas).
            </p>
            <OrderPicker value={order} onChange={setOrder} idPrefix="bulk-order" />
            <div className="flex flex-col gap-1">
              <span className="label-overline">Limite máximo de produtos</span>
              <input
                data-testid="bulk-max-items"
                type="number"
                min={1}
                max={1000}
                value={maxItems}
                onChange={(e) => setMaxItems(Number(e.target.value) || 200)}
                className="text-sm border border-border rounded-sm px-3 py-2 focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
              />
              <span className="text-xs text-muted-foreground">
                Recomendado: comece com 50 e aumente conforme necessário.
              </span>
            </div>
            <div className="flex gap-2 justify-end">
              <button
                onClick={() => setEnrichAllOpen(false)}
                className="text-sm px-4 py-2 border border-border hover:bg-zinc-50"
              >
                Cancelar
              </button>
              <button
                data-testid="confirm-enrich-all"
                onClick={startEnrichAll}
                className="text-sm px-4 py-2 bg-[#EE7B22] text-white hover:bg-[#C9651A]"
              >
                Iniciar
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
