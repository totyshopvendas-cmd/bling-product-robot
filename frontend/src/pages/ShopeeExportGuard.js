import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { endpoints } from "@/lib/api";
import { logger } from "@/lib/logger";
import { ShopeeMappingPicker } from "@/components/ShopeeMappingPicker";
import { toast } from "sonner";
import {
  CheckCircle2, ExternalLink, Link2, Loader2, RefreshCw,
  Save, ShieldAlert, ShieldCheck, Store, Ban, Search,
} from "lucide-react";

const POLL_MS = 5000;

export default function ShopeeExportGuardPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [status, setStatus] = useState(null);
  const [blocked, setBlocked] = useState([]);
  const [mappings, setMappings] = useState([]);
  const [form, setForm] = useState({ partner_id: "", partner_key: "" });
  const [saving, setSaving] = useState(false);
  const [busySync, setBusySync] = useState(false);
  const [busyValidation, setBusyValidation] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    try {
      const [sRes, bRes, mRes] = await Promise.allSettled([
        endpoints.shopeeStatus(),
        endpoints.shopeeValidationProducts("BLOCKED", 50),
        endpoints.shopeeMappings("", 300),
      ]);
      if (sRes.status === "fulfilled") {
        setStatus(sRes.value.data);
        const masked = sRes.value.data?.partner_id_masked;
        if (masked) {
          setForm((prev) => (prev.partner_id ? prev : { ...prev, partner_id: masked }));
        }
      }
      if (bRes.status === "fulfilled") setBlocked(bRes.value.data.items || []);
      if (mRes.status === "fulfilled") setMappings(mRes.value.data.items || []);
      const failed = [sRes, bRes, mRes].find((r) => r.status === "rejected");
      if (failed) logger.error("shopee guard load", failed.reason);
    } finally {
      setRefreshing(false);
      setBusySync(false);
      setBusyValidation(false);
    }
  }, []);

  useEffect(() => {
    const connected = searchParams.get("shopee");
    const error = searchParams.get("shopee_error");
    if (connected === "connected") {
      toast.success("Shopee conectada com sucesso");
      setSearchParams({});
    } else if (error) {
      toast.error(`Erro Shopee: ${error}`);
      setSearchParams({});
    }
  }, [searchParams, setSearchParams]);

  useEffect(() => {
    load();
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const saveCredentials = async (e) => {
    e.preventDefault();
    if (!form.partner_id || !form.partner_key) {
      toast.error("Preencha Partner ID e Partner Key");
      return;
    }
    setSaving(true);
    try {
      await endpoints.shopeeSaveCredentials(form.partner_id, form.partner_key);
      toast.success("Credenciais Shopee salvas");
      setForm((prev) => ({ ...prev, partner_key: "" }));
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Erro ao salvar credenciais");
    } finally {
      setSaving(false);
    }
  };

  const connectShopee = async () => {
    try {
      const { data } = await endpoints.shopeeAuthorizeUrl();
      window.location.href = data.url;
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Erro ao gerar URL de conexão");
    }
  };

  const syncCategories = async () => {
    setBusySync(true);
    try {
      const { data } = await endpoints.shopeeSyncCategories(true);
      if (data.ok) {
        toast.success("Sincronização Shopee iniciada");
      } else {
        toast.warning(data.reason || "Sincronização já em andamento");
      }
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Erro ao iniciar sincronização");
      setBusySync(false);
    }
  };

  const runValidation = async (applyBlocking) => {
    setBusyValidation(true);
    try {
      const { data } = await endpoints.shopeeRunValidation(1000, applyBlocking);
      if (data.ok) {
        toast.success(applyBlocking
          ? "Validação Shopee iniciada — produtos reprovados serão bloqueados"
          : "Análise (prévia) iniciada — nada será alterado no Bling");
      } else {
        toast.warning(data.reason || "Validação já em andamento");
      }
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Erro ao iniciar validação");
      setBusyValidation(false);
    }
  };

  const statusText = useMemo(() => {
    if (!status) return "Carregando…";
    if (status.connected) return "Loja conectada e protegida";
    if (status.configured) return "Credenciais salvas — falta autorizar a loja";
    return "Configuração pendente";
  }, [status]);

  const categoryRun = status?.category_sync || {};
  const validationRun = status?.validation_run || {};

  return (
    <div className="space-y-6" data-testid="shopee-guard-page">
      <header className="flex flex-col lg:flex-row lg:items-start lg:justify-between gap-4">
        <div className="max-w-3xl">
          <div className="label-overline mb-1">Shopee + Bling</div>
          <h1 className="font-display text-4xl font-bold tracking-tight text-zinc-900">
            Guardião de Exportação Shopee
          </h1>
          <p className="text-sm text-muted-foreground mt-2">
            Conecta a Shopee, sincroniza as categorias oficiais com o Bling e
            <strong> bloqueia automaticamente</strong> produtos que a Shopee tem alta chance de rejeitar.
            Novos produtos entram no guardião automaticamente quando passam pelo enriquecimento.
          </p>
        </div>
        <button
          type="button"
          data-testid="refresh-shopee-guard"
          onClick={() => { setRefreshing(true); load(); }}
          className="inline-flex items-center gap-2 border border-border bg-white px-4 py-2 text-sm hover:bg-zinc-50"
        >
          <RefreshCw className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`} /> Atualizar
        </button>
      </header>

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div className="border border-border bg-white p-5 space-y-3" data-testid="shopee-status-card">
          <div className="flex items-center gap-2 text-zinc-900 font-semibold">
            {status?.connected ? <ShieldCheck className="h-5 w-5 text-emerald-600" /> : <ShieldAlert className="h-5 w-5 text-amber-600" />}
            {statusText}
          </div>
          <div className="text-sm text-zinc-700 space-y-1">
            <div data-testid="shopee-partner-id">Partner ID: <span className="font-mono">{status?.partner_id_masked || "—"}</span></div>
            <div data-testid="shopee-shop-id">Shop ID: <span className="font-mono">{status?.shop_id || "—"}</span></div>
            <div data-testid="shopee-redirect-uri">Callback: <span className="font-mono break-all">{status?.redirect_uri || "—"}</span></div>
          </div>
          <div className="flex flex-wrap gap-2 text-xs">
            <span className="px-2 py-1 bg-emerald-50 border border-emerald-200 text-emerald-800">Mapeamentos: {status?.mapping_count ?? "—"}</span>
            <span className="px-2 py-1 bg-rose-50 border border-rose-200 text-rose-800">Bloqueados: {status?.blocked_count ?? "—"}</span>
            <span className="px-2 py-1 bg-blue-50 border border-blue-200 text-blue-800">Aprovados: {status?.approved_count ?? "—"}</span>
          </div>
          <button
            type="button"
            data-testid="connect-shopee-btn"
            onClick={connectShopee}
            disabled={!status?.configured}
            className="bg-[#EE7B22] text-white text-sm font-medium px-4 py-2 rounded-sm hover:bg-[#C9651A] disabled:opacity-40 inline-flex items-center gap-2"
          >
            <Link2 className="h-4 w-4" /> Conectar Shopee
          </button>
        </div>

        <form onSubmit={saveCredentials} className="border border-border bg-white p-5 space-y-3 xl:col-span-2">
          <div className="flex items-center gap-2 font-semibold text-zinc-900">
            <Store className="h-5 w-5 text-[#EE7B22]" /> Credenciais da Open Platform
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="label-overline">Partner ID</label>
              <input
                data-testid="shopee-partner-id-input"
                value={form.partner_id}
                onChange={(e) => setForm((prev) => ({ ...prev, partner_id: e.target.value }))}
                placeholder="Shopee Partner ID"
                className="w-full text-sm border border-border rounded-sm px-3 py-2.5 mt-1 focus:outline-none focus:ring-2 focus:ring-[#EE7B22] font-mono"
              />
            </div>
            <div>
              <label className="label-overline">Partner Key</label>
              <input
                data-testid="shopee-partner-key-input"
                type="password"
                value={form.partner_key}
                onChange={(e) => setForm((prev) => ({ ...prev, partner_key: e.target.value }))}
                placeholder={status?.configured ? "•••••••• (preencha só para alterar)" : "Cole a Partner Key aqui"}
                className="w-full text-sm border border-border rounded-sm px-3 py-2.5 mt-1 focus:outline-none focus:ring-2 focus:ring-[#EE7B22] font-mono"
              />
            </div>
          </div>
          <div className="text-xs text-muted-foreground">
            Use o tipo de app <strong>Seller In House System</strong>. Depois de salvar, clique em <strong>Conectar Shopee</strong>
            para autorizar sua loja real e gerar Shop ID + tokens automaticamente.
          </div>
          <div className="flex flex-wrap gap-3">
            <button
              data-testid="save-shopee-creds"
              type="submit"
              disabled={saving}
              className="bg-zinc-900 text-white text-sm font-medium px-4 py-2 rounded-sm hover:bg-zinc-700 disabled:opacity-40 inline-flex items-center gap-2"
            >
              {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              Salvar credenciais
            </button>
            <a
              href="https://open.shopee.com/console"
              target="_blank"
              rel="noreferrer"
              data-testid="open-shopee-console-link"
              className="inline-flex items-center gap-2 text-sm border border-border px-4 py-2 hover:bg-zinc-50"
            >
              <ExternalLink className="h-4 w-4" /> Abrir console Shopee
            </a>
          </div>
        </form>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <div className="border border-border bg-white p-5 space-y-4" data-testid="shopee-sync-card">
          <div className="flex items-center justify-between gap-4">
            <div>
              <h2 className="font-display text-xl font-bold">1. Sincronizar categorias Shopee → Bling</h2>
              <p className="text-sm text-muted-foreground mt-1">
                Busca a árvore oficial da Shopee, escolhe a melhor categoria folha para cada categoria do Bling
                e grava o vínculo na loja Shopee do Bling.
              </p>
            </div>
            <button
              type="button"
              data-testid="run-shopee-category-sync"
              onClick={syncCategories}
              disabled={!status?.connected || busySync || categoryRun?.running}
              className="bg-emerald-600 text-white text-sm font-medium px-4 py-2 rounded-sm hover:bg-emerald-700 disabled:opacity-40 inline-flex items-center gap-2"
            >
              {(busySync || categoryRun?.running) ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}
              Sincronizar categorias
            </button>
          </div>
          <div className="text-sm text-zinc-700 space-y-1" data-testid="shopee-category-sync-status">
            <div>Status: <strong>{categoryRun?.phase || categoryRun?.status || "idle"}</strong></div>
            <div>Processados: <strong>{categoryRun?.processed ?? 0}</strong> / <strong>{categoryRun?.total ?? 0}</strong></div>
            <div>Aplicados no Bling: <strong>{categoryRun?.applied ?? 0}</strong></div>
            <div>Para revisão: <strong>{categoryRun?.review ?? 0}</strong></div>
          </div>
        </div>

        <div className="border border-border bg-white p-5 space-y-4" data-testid="shopee-validation-card">
          <div className="flex items-center justify-between gap-4">
            <div>
              <h2 className="font-display text-xl font-bold">2. Validar catálogo e bloquear reprovados</h2>
              <p className="text-sm text-muted-foreground mt-1">
                Analisa produtos antigos e novos. Se faltar categoria Shopee, imagem, preço, estoque, dimensões
                ou atributos obrigatórios, o vínculo da Shopee é removido automaticamente do produto.
              </p>
            </div>
            <div className="flex flex-col gap-2 shrink-0">
              <button
                type="button"
                data-testid="run-shopee-validation-preview"
                onClick={() => runValidation(false)}
                disabled={!status?.connected || busyValidation || validationRun?.running}
                className="border border-zinc-900 text-zinc-900 text-sm font-medium px-4 py-2 rounded-sm hover:bg-zinc-100 disabled:opacity-40 inline-flex items-center gap-2"
              >
                <Search className="h-4 w-4" /> Só analisar (prévia)
              </button>
              <button
                type="button"
                data-testid="run-shopee-validation"
                onClick={() => runValidation(true)}
                disabled={!status?.connected || busyValidation || validationRun?.running}
                className="bg-rose-600 text-white text-sm font-medium px-4 py-2 rounded-sm hover:bg-rose-700 disabled:opacity-40 inline-flex items-center gap-2"
              >
                {(busyValidation || validationRun?.running) ? <Loader2 className="h-4 w-4 animate-spin" /> : <Ban className="h-4 w-4" />}
                Validar e bloquear
              </button>
            </div>
          </div>
          <div className="text-sm text-zinc-700 space-y-1" data-testid="shopee-validation-status">
            <div>Status: <strong>{validationRun?.status || (validationRun?.running ? "running" : "idle")}</strong>{validationRun?.apply_blocking === false ? " (prévia)" : ""}</div>
            <div>Processados: <strong>{validationRun?.processed ?? 0}</strong> / <strong>{validationRun?.total ?? 0}</strong></div>
            <div>Aprovados: <strong>{validationRun?.approved ?? 0}</strong></div>
            <div>Bloqueados: <strong>{validationRun?.blocked ?? 0}</strong></div>
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <section className="border border-border bg-white p-5 space-y-3" data-testid="shopee-blocked-products">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-display text-xl font-bold">Produtos bloqueados</h2>
            <span className="text-xs px-2 py-1 bg-rose-50 border border-rose-200 text-rose-800">{blocked.length} itens</span>
          </div>
          {blocked.length === 0 ? (
            <div className="text-sm text-muted-foreground">Nenhum produto bloqueado até agora.</div>
          ) : (
            <div className="space-y-3">
              {blocked.map((item) => (
                <div key={item.product_id} className="border border-zinc-200 p-3 rounded-sm" data-testid={`blocked-product-${item.product_id}`}>
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span className="font-semibold text-zinc-900">{item.sku}</span>
                    <span className="text-zinc-500">{item.name}</span>
                  </div>
                  <div className="mt-2 text-xs text-rose-800 space-y-1">
                    {(item.blocking_reasons || []).slice(0, 4).map((reason) => (
                      <div key={reason}>• {reason}</div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="border border-border bg-white p-5 space-y-3" data-testid="shopee-category-mappings">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-display text-xl font-bold">Mapeamentos Shopee</h2>
            <span className="text-xs px-2 py-1 bg-blue-50 border border-blue-200 text-blue-800">Top {mappings.length}</span>
          </div>
          <div className="space-y-3 max-h-[560px] overflow-auto pr-1">
            {mappings.map((item) => (
              <div key={`${item.bling_category_id}-${item.shopee_category_id || "x"}`} className="border border-zinc-200 p-3 rounded-sm" data-testid={`mapping-${item.bling_category_id}`}>
                <div className="text-sm font-semibold text-zinc-900">{item.bling_category_name}</div>
                <div className="text-xs text-zinc-600 mt-1">{item.shopee_category_path || "Sem match automático"}</div>
                <div className="flex flex-wrap gap-2 mt-2 text-xs">
                  <span className="px-2 py-1 border border-zinc-200 bg-zinc-50">Confiança: {(Number(item.confidence || 0) * 100).toFixed(0)}%</span>
                  <span className={`px-2 py-1 border ${item.applied ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-amber-200 bg-amber-50 text-amber-800"}`}>
                    {item.status === "manual" ? "Manual" : item.applied ? "Aplicado no Bling" : item.status === "review" ? "Revisar" : "Mapeado"}
                  </span>
                  <ShopeeMappingPicker mapping={item} onSaved={load} />
                </div>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
