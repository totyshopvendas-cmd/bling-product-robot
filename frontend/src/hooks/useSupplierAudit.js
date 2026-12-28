import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";

const message = (error) => typeof error?.response?.data?.detail === "string" ? error.response.data.detail : "Não foi possível concluir a consulta. Tente novamente.";

export const useSupplierAudit = (kind) => {
  const [run, setRun] = useState(null);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [filter, setFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [starting, setStarting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    try { const { data } = await api.get(`/supplier-audits/${kind}/latest`); setRun(data.run); setError(""); }
    catch (e) { setError(message(e)); }
    finally { setLoading(false); }
  }, [kind]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (run?.status !== "running") return;
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [run?.status, load]);
  useEffect(() => { setOffset(0); }, [filter, search, run?.id]);
  useEffect(() => {
    let active = true;
    if (!run?.id) return;
    api.get(`/supplier-audits/runs/${run.id}/items`, { params: { state: filter, q: search, offset, limit: 50 } })
      .then(({ data }) => { if (active) { setItems(data.items); setTotal(data.total); } })
      .catch((e) => { if (active) setError(message(e)); });
    return () => { active = false; };
  }, [run?.id, run?.total, run?.status, filter, search, offset]);
  const start = async (skus = []) => {
    setStarting(true); setError("");
    try { const { data } = await api.post(`/supplier-audits/${kind}/runs`, { skus }); setRun(data.run); setItems([]); setTotal(0); }
    catch (e) { setError(message(e)); }
    finally { setStarting(false); }
  };
  const download = async () => {
    setExporting(true); setError("");
    try {
      const { data } = await api.get(`/supplier-audits/runs/${run.id}/csv`, { responseType: "blob" });
      const url = URL.createObjectURL(data);
      const link = document.createElement("a");
      link.dataset.testid = "audit-csv-download-link"; link.href = url; link.download = `conferencia-${kind}.csv`;
      document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    } catch (e) { setError(message(e)); }
    finally { setExporting(false); }
  };
  return { run, items, total, offset, setOffset, filter, setFilter, search, setSearch, loading, starting, exporting, error, load, start, download };
};