import { useEffect, useState, useCallback } from "react";
import { useSearchParams } from "react-router-dom";
import { endpoints } from "@/lib/api";
import { logger } from "@/lib/logger";
import { CheckCircle2, Link2, KeyRound, Save, Lock, AlertTriangle, Unplug } from "lucide-react";
import { toast } from "sonner";
import AISettings from "@/components/AISettings";
import BackupSettings from "@/components/BackupSettings";

export default function SettingsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cfg, setCfg] = useState(null);
  const [jd, setJd] = useState({ configured: false, username: "" });
  const [creds, setCreds] = useState({ username: "", password: "" });
  const [saving, setSaving] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [savingBling, setSavingBling] = useState(false);
  const [blingId, setBlingId] = useState("");
  const [blingSecret, setBlingSecret] = useState("");
  const [lastError, setLastError] = useState("");

  useEffect(() => {
    const blingConn = searchParams.get("bling");
    const blingErr = searchParams.get("bling_error");
    if (blingConn === "connected") {
      toast.success("Bling conectado com sucesso");
      setLastError("");
      setSearchParams({});
    } else if (blingErr) {
      setLastError(blingErr);
      toast.error("Erro Bling: " + blingErr);
      setSearchParams({});
    }
  }, [searchParams, setSearchParams]);

  const load = useCallback(async () => {
    const origin = window.location.origin;
    const [bRes, jRes] = await Promise.allSettled([
      endpoints.blingOAuthConfig(origin),
      endpoints.getJohnDropStatus(),
    ]);
    if (bRes.status === "fulfilled") {
      const b = bRes.value;
      setCfg(b.data);
      if (b.data?.client_id) setBlingId((v) => v || b.data.client_id);
    } else {
      logger.error("Failed to load Bling settings:", bRes.reason);
    }
    if (jRes.status === "fulfilled") {
      const j = jRes.value;
      setJd(j.data);
      if (j.data?.username) setCreds((c) => ({ ...c, username: j.data.username }));
    } else {
      logger.error("Failed to load JohnDrop settings:", jRes.reason);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const saveBlingApp = async () => {
    if (!blingId.trim()) {
      toast.error("Informe o Client ID do Bling");
      return;
    }
    if (!blingSecret.trim() && !cfg?.has_secret) {
      toast.error("Informe o Client Secret do Bling");
      return;
    }
    setSavingBling(true);
    try {
      await endpoints.saveBlingApp(blingId.trim(), blingSecret.trim());
      setBlingSecret("");
      toast.success("Credenciais do Bling salvas");
      await load();
    } catch (e) {
      const detail = e.response?.data?.detail || e.message;
      toast.error(typeof detail === "string" ? detail : "Falha ao salvar credenciais");
    } finally {
      setSavingBling(false);
    }
  };

  const connectBling = async () => {
    setConnecting(true);
    setLastError("");
    try {
      if (blingSecret.trim() || (blingId.trim() && blingId.trim() !== cfg?.client_id)) {
        await endpoints.saveBlingApp(blingId.trim(), blingSecret.trim());
      }
      const { data } = await endpoints.blingAuthorizeUrl(window.location.origin);
      const authUrl = data?.url;
      if (!authUrl) throw new Error("Não foi possível abrir o Bling");
      toast.info("Abrindo o Bling… autorize e você volta para cá");
      window.location.assign(authUrl);
    } catch (e) {
      const detail = e.response?.data?.detail || e.message;
      setLastError(typeof detail === "string" ? detail : "Falha ao conectar");
      toast.error("Falha ao conectar o Bling");
      setConnecting(false);
    }
  };

  const disconnectBling = async () => {
    try {
      await endpoints.blingDisconnect();
      toast.info("Bling desconectado");
      load();
    } catch (e) {
      const detail = e?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Falha ao desconectar o Bling");
    }
  };

  const saveJd = async (e) => {
    e.preventDefault();
    if (!creds.username || !creds.password) {
      toast.error("Preencha usuário e senha");
      return;
    }
    setSaving(true);
    try {
      await endpoints.setJohnDropCreds(creds.username, creds.password);
      toast.success("Credenciais JohnDrop salvas");
      load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Falha ao salvar credenciais JohnDrop");
    } finally {
      setSaving(false);
    }
  };

  const keysOk = Boolean(cfg?.configured);
  const redirectUri = cfg?.redirect_uri || `${window.location.origin}/api/bling/callback`;

  return (
    <div className="space-y-6">
      <div>
        <div className="label-overline mb-1">Integrações</div>
        <h1 className="font-display text-3xl font-bold tracking-tighter">Configurações</h1>
        <p className="text-sm text-muted-foreground mt-1">
          Conecte sua conta Bling, cadastre as credenciais JohnDrop e configure sua chave de IA.
        </p>
      </div>

      {/* Bling */}
      <div className="border border-border bg-white p-6 space-y-4">
        <div className="flex items-start justify-between">
          <div className="flex items-start gap-3">
            <div className="h-10 w-10 rounded-sm bg-[#0066FF] grid place-items-center text-white font-display font-bold">
              B
            </div>
            <div>
              <div className="font-display text-lg font-bold tracking-tight">Bling ERP — API v3</div>
              <div className="text-xs text-muted-foreground">OAuth 2.0 com refresh automático</div>
            </div>
          </div>
          {cfg?.connected ? (
            <span className="text-xs px-3 py-1 bg-emerald-100 text-emerald-700 border border-emerald-300 rounded-sm uppercase font-semibold inline-flex items-center gap-1.5">
              <CheckCircle2 className="h-3.5 w-3.5" /> Conectado
            </span>
          ) : (
            <span className="text-xs px-3 py-1 bg-zinc-100 text-zinc-700 border border-zinc-300 rounded-sm uppercase font-semibold">
              Desconectado
            </span>
          )}
        </div>

        {lastError && (
          <div className="flex items-start gap-2 text-sm text-rose-800 bg-rose-50 border border-rose-200 rounded-sm p-3">
            <AlertTriangle className="h-4 w-4 mt-0.5 shrink-0" />
            <p>{lastError}</p>
          </div>
        )}

        {cfg?.connected ? (
          <div className="space-y-2">
            <div className="text-xs">
              <span className="label-overline mr-2">Expira em</span>
              <span className="font-mono">{cfg.expires_at && new Date(cfg.expires_at).toLocaleString("pt-BR")}</span>
            </div>
            <button
              data-testid="disconnect-bling-btn"
              onClick={disconnectBling}
              className="text-sm border border-rose-300 text-rose-600 px-4 py-2 rounded-sm hover:bg-rose-50 inline-flex items-center gap-2"
            >
              <Unplug className="h-4 w-4" /> Desconectar
            </button>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label className="label-overline">Client ID do app Bling</label>
                <input
                  data-testid="bling-client-id"
                  value={blingId}
                  onChange={(e) => setBlingId(e.target.value)}
                  placeholder="Chave longa em Central de Extensões → Informações do app"
                  className="w-full text-sm border border-border rounded-sm px-3 py-2.5 mt-1 font-mono focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
                />
              </div>
              <div>
                <label className="label-overline">Client Secret do app Bling</label>
                <input
                  data-testid="bling-client-secret"
                  type="password"
                  autoComplete="off"
                  value={blingSecret}
                  onChange={(e) => setBlingSecret(e.target.value)}
                  placeholder={cfg?.has_secret ? "•••••••• (salvo — preencha só para trocar)" : "Cole o Client Secret"}
                  className="w-full text-sm border border-border rounded-sm px-3 py-2.5 mt-1 font-mono focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
                />
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={saveBlingApp}
                disabled={savingBling}
                className="text-sm border border-border px-4 py-2.5 rounded-sm hover:bg-zinc-50 disabled:opacity-50 inline-flex items-center gap-2"
              >
                <Save className="h-4 w-4" /> {savingBling ? "Salvando…" : "Salvar credenciais"}
              </button>
              <button
                data-testid="connect-bling-btn"
                onClick={connectBling}
                disabled={connecting || !keysOk}
                className="bg-[#EE7B22] text-white text-sm font-medium px-5 py-2.5 rounded-sm hover:bg-[#C9651A] disabled:opacity-50 inline-flex items-center gap-2"
              >
                <Link2 className="h-4 w-4" /> {connecting ? "Abrindo o Bling…" : "Conectar Bling"}
              </button>
            </div>
            {!keysOk && (
              <p className="text-xs text-muted-foreground">
                Preencha Client ID e Client Secret acima (ou no arquivo backend/.env), salve e clique em Conectar Bling.
              </p>
            )}
          </div>
        )}

        <div className="border border-border bg-zinc-50 p-4 space-y-2">
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-zinc-500" />
            <span className="label-overline">Link de redirecionamento (cole no app Bling)</span>
          </div>
          <code data-testid="bling-redirect-uri" className="block text-xs font-mono break-all bg-white border border-border px-3 py-2">
            {redirectUri}
          </code>
          <p className="text-xs text-muted-foreground">
            No Bling: Central de Extensões → Área do Integrador → Informações do app → Link de redirecionamento.
          </p>
        </div>
      </div>

      {/* JohnDrop credentials */}
      <form onSubmit={saveJd} className="border border-border bg-white p-6 space-y-4">
        <div className="flex items-start justify-between">
          <div className="flex items-start gap-3">
            <div className="h-10 w-10 rounded-sm bg-[#7C3AED] grid place-items-center text-white font-display font-bold">
              J
            </div>
            <div>
              <div className="font-display text-lg font-bold tracking-tight">Fornecedor JohnDrop</div>
              <div className="text-xs text-muted-foreground">app.jonhdrop.com.br</div>
            </div>
          </div>
          {jd?.configured && (
            <span className="text-xs px-3 py-1 bg-emerald-100 text-emerald-700 border border-emerald-300 rounded-sm uppercase font-semibold inline-flex items-center gap-1.5">
              <CheckCircle2 className="h-3.5 w-3.5" /> Configurado
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="label-overline">Usuário (e-mail)</label>
            <input
              data-testid="jd-username-input"
              type="email"
              value={creds.username}
              onChange={(e) => setCreds((c) => ({ ...c, username: e.target.value }))}
              placeholder="email@exemplo.com"
              className="w-full text-sm border border-border rounded-sm px-3 py-2.5 mt-1 focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
            />
          </div>
          <div>
            <label className="label-overline">Senha</label>
            <input
              data-testid="jd-password-input"
              type="password"
              value={creds.password}
              onChange={(e) => setCreds((c) => ({ ...c, password: e.target.value }))}
              placeholder={jd.configured ? "•••••••• (preencha para alterar)" : "Senha JohnDrop"}
              className="w-full text-sm border border-border rounded-sm px-3 py-2.5 mt-1 focus:outline-none focus:ring-2 focus:ring-[#EE7B22]"
            />
          </div>
        </div>

        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Lock className="h-3.5 w-3.5" />
          Credenciais são armazenadas apenas no banco local da aplicação.
        </div>

        <button
          data-testid="save-jd-btn"
          type="submit"
          disabled={saving}
          className="bg-[#EE7B22] text-white text-sm font-medium px-5 py-2.5 rounded-sm hover:bg-[#C9651A] disabled:opacity-50 inline-flex items-center gap-2"
        >
          <Save className="h-4 w-4" />
          {saving ? "Salvando…" : "Salvar Credenciais"}
        </button>
      </form>

      {/* Inteligência Artificial */}
      <AISettings />

      {/* Backup */}
      <BackupSettings />
    </div>
  );
}
