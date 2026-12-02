import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, endpoints } from "@/lib/api";
import { AlertTriangle, ArrowRight, Bot, CheckCircle2, Clock3, Database, Package, RefreshCw, ShieldCheck, Sparkles } from "lucide-react";

const POLL_MS = 5000;

function StateBadge({ ok, label, pending = false }) {
  const tone = pending
    ? "bg-amber-50 border-amber-200 text-amber-800"
    : ok
      ? "bg-emerald-50 border-emerald-200 text-emerald-800"
      : "bg-rose-50 border-rose-200 text-rose-800";
  return (
    <span className={`inline-flex items-center gap-1.5 px-2 py-1 text-xs font-semibold border rounded-sm ${tone}`}>
      {pending ? <Clock3 className="h-3.5 w-3.5" /> : ok ? <CheckCircle2 className="h-3.5 w-3.5" /> : <AlertTriangle className="h-3.5 w-3.5" />}
      {label}
    </span>
  );
}

function ActionCard({ to, icon: Icon, eyebrow, title, description, tone = "orange" }) {
  const colors = tone === "blue" ? "border-sky-200 hover:border-sky-400" : tone === "green" ? "border-emerald-200 hover:border-emerald-400" : "border-orange-200 hover:border-orange-400";
  return (
    <Link to={to} className={`group border bg-white p-5 transition-colors ${colors}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="rounded-sm bg-zinc-100 p-2"><Icon className="h-5 w-5 text-zinc-700" /></div>
        <ArrowRight className="h-4 w-4 text-zinc-400 group-hover:text-[#EE7B22]" />
      </div>
      <div className="label-overline mt-5">{eyebrow}</div>
      <div className="font-display text-xl font-bold tracking-tight mt-1">{title}</div>
      <p className="text-sm text-muted-foreground mt-2 leading-relaxed">{description}</p>
    </Link>
  );
}

export default function CoreDashboard() {
  const [data, setData] = useState({ ready: null, john: null, dropper: null, enrich: null, queue: null });
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    const next = { ready: null, john: null, dropper: null, enrich: null, queue: null };
    try { next.ready = (await api.get("/system/ready")).data; } catch (_) { /* painel continua mostrando o que foi possível ler */ }
    try { next.john = (await endpoints.robotStatus()).data; } catch (_) { /* opcional */ }
    try { next.dropper = (await endpoints.dropperStatus()).data; } catch (_) { /* opcional */ }
    try { next.enrich = (await api.get("/bling/enrichment/stats")).data; } catch (_) { /* opcional */ }
    try { next.queue = (await api.get("/enrich/queue?limit=5")).data; } catch (_) { /* opcional */ }
    setData(next);
    setLoading(false);
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const ready = data.ready || {};
  const configured = Boolean(ready.johndrop || data.dropper?.configured);
  const blingOk = Boolean(ready.bling);
  const queueCount = data.queue?.pending || data.queue?.processing || 0;

  return (
    <div className="space-y-7" data-testid="core-dashboard">
      <div className="flex flex-col md:flex-row md:items-end justify-between gap-4">
        <div>
          <div className="label-overline mb-1">Operação enxuta</div>
          <h1 className="font-display text-3xl md:text-4xl font-bold tracking-tighter">Robôs e Enriquecimento</h1>
          <p className="text-sm text-muted-foreground mt-2 max-w-2xl">Uma tela simples para capturar produtos no JohnDrop ou Dropper e acompanhar o enriquecimento seguro no Bling.</p>
        </div>
        <button onClick={load} className="border border-border bg-white px-4 py-2 text-sm inline-flex items-center gap-2 self-start"><RefreshCw className="h-4 w-4" />Atualizar</button>
      </div>

      <div className="border border-sky-200 bg-sky-50 p-5 flex items-start gap-3">
        <ShieldCheck className="h-5 w-5 text-sky-700 mt-0.5 shrink-0" />
        <div className="text-sm text-sky-950"><strong>Cadastro protegido:</strong> os robôs começam em modo teste. Antes do modo real, o sistema valida título, SKU, preço, estoque e dados obrigatórios. O Bling só é enriquecido depois que a integração nativa entregar o produto.</div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div className="border border-border bg-white p-4"><div className="label-overline">Fornecedores</div><div className="font-display text-2xl font-bold mt-1">{configured ? "Configurado" : "Pendente"}</div><StateBadge ok={configured} label={configured ? "Pronto para testar" : "Configurar credenciais"} /></div>
        <div className="border border-border bg-white p-4"><div className="label-overline">Bling</div><div className="font-display text-2xl font-bold mt-1">{blingOk ? "Conectado" : "Pendente"}</div><StateBadge ok={blingOk} label={blingOk ? "Enriquecimento disponível" : "Conectar nas configurações"} /></div>
        <div className="border border-border bg-white p-4"><div className="label-overline">Fila pós-sincronização</div><div className="font-display text-2xl font-bold mt-1">{queueCount}</div><StateBadge ok={queueCount === 0} pending={queueCount > 0} label={queueCount ? "Aguardando Bling" : "Sem pendências"} /></div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <ActionCard to="/robo" icon={Bot} eyebrow="Fornecedor 1" title="Robô JohnDrop" description="Capturar, analisar e cadastrar produtos em modo teste ou real, sem escrever diretamente no Bling." />
        <ActionCard to="/dropper" icon={Package} eyebrow="Fornecedor 2" title="Robô Dropper" description="Usar o mesmo fluxo seguro para o catálogo Dropper, com preço e validações independentes." tone="blue" />
        <ActionCard to="/bling" icon={Sparkles} eyebrow="Depois do sync" title="Enriquecimento Bling" description="Acompanhar descrição, marca, categoria, variações, imagens e histórico por SKU." tone="green" />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="border border-border bg-white p-5">
          <div className="flex items-center gap-2"><Database className="h-4 w-4 text-[#EE7B22]" /><span className="label-overline">Último estado</span></div>
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex justify-between gap-4"><span>JohnDrop</span><strong>{data.john?.state || "—"}</strong></div>
            <div className="flex justify-between gap-4"><span>Dropper</span><strong>{data.dropper?.state || "—"}</strong></div>
            <div className="flex justify-between gap-4"><span>Enriquecimentos concluídos</span><strong>{data.enrich?.success ?? "—"}</strong></div>
            <div className="flex justify-between gap-4"><span>Enriquecimentos com erro</span><strong className="text-rose-600">{data.enrich?.errors ?? "—"}</strong></div>
          </div>
        </div>
        <div className="border border-border bg-white p-5">
          <div className="flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-emerald-600" /><span className="label-overline">Regras da nova operação</span></div>
          <ul className="mt-4 text-sm text-muted-foreground space-y-2 list-disc pl-5">
            <li>Modo teste antes de qualquer cadastro real.</li>
            <li>Título limpo, com até 60 caracteres e SKU no final.</li>
            <li>Preço somente quando houver correspondência na tabela.</li>
            <li>Variações e imagens tratadas sem inventar dados.</li>
            <li>Falha parcial registrada por produto e por variação.</li>
          </ul>
        </div>
      </div>

      {loading && <div className="text-xs text-muted-foreground">Carregando estado dos robôs…</div>}
    </div>
  );
}
