import axios from "axios";

const BACKEND_URL = (process.env.REACT_APP_BACKEND_URL || "").replace(/\/$/, "");
export const API_BASE = BACKEND_URL ? `${BACKEND_URL}/api` : "/api";

const API_TIMEOUT_MS = 60000;

export const api = axios.create({
  baseURL: API_BASE,
  timeout: API_TIMEOUT_MS,
  withCredentials: !BACKEND_URL,
});

// Sessão expirou (servidor com APP_PASSWORD) → volta para a tela de login.
api.interceptors.response.use(
  (res) => res,
  (err) => {
    const url = err?.config?.url || "";
    if (err?.response?.status === 401 && !url.includes("/auth/")) {
      window.dispatchEvent(new Event("totyshop:auth-required"));
    }
    return Promise.reject(err);
  },
);

export const endpoints = {
  dashboardStats: () => api.get("/dashboard/stats"),
  activityOverview: () => api.get("/activity/overview"),
  notificationRead: (id) => api.post(`/activity/notifications/${id}/read`),
  notificationsReadAll: () => api.post("/activity/notifications/read-all"),
  stockSyncSchedule: () => api.get("/stock-sync/schedule"),
  saveStockSyncSchedule: (payload) => api.put("/stock-sync/schedule", payload),
  magaluPreview: (payload) => api.post("/magalu/preview", payload),
  magaluExport: (payload) => api.post("/magalu/export", payload, { responseType: "blob" }),
  blingAuditStatus: () => api.get("/bling-audit/status"),
  blingAuditPreviewStart: (max_products = 1000) => api.post("/bling-audit/preview/start", { full_catalog: true, max_products }),
  blingAuditIssues: (kind = "all", limit = 100) => api.get("/bling-audit/issues", { params: { kind, limit } }),
  blingAuditSafeCorrectionsStart: (max_products = 50) => api.post("/bling-audit/safe-corrections/start", { max_products }),
  variationsAnalyze: (payload) => api.post("/variations/analyze", payload),

  cleanTitle: (raw_title, sku, use_llm_fallback = false) =>
    api.post("/titles/clean", { raw_title, sku, use_llm_fallback }),
  cleanTitleBatch: (items) => api.post("/titles/clean/batch", { items }),

  uploadPricing: (file) => {
    const fd = new FormData();
    fd.append("file", file);
    // Deixa o navegador/axios definir o Content-Type com o boundary correto.
    return api.post("/pricing/upload", fd, { timeout: 180000 });
  },
  pricingStats: () => api.get("/pricing/stats"),
  lookupPrice: (cost) => api.get(`/pricing/lookup?cost=${cost}`),

  blingAuthorizeUrl: (origin) =>
    api.get("/bling/authorize-url", { params: origin ? { origin } : {} }),
  blingOAuthConfig: (origin) =>
    api.get("/bling/oauth-config", { params: origin ? { origin } : {} }),
  blingStatus: () => api.get("/bling/status"),
  blingPing: () => api.get("/bling/ping"),
  blingCredentialsCheck: () => api.get("/bling/credentials-check"),
  blingDisconnect: () => api.post("/bling/disconnect"),
  saveBlingApp: (client_id, client_secret) =>
    api.post("/settings/bling-app", { client_id, client_secret }),
  blingProducts: (pagina = 1, limite = 20) =>
    api.get(`/bling/products?pagina=${pagina}&limite=${limite}`),

  shopeeStatus: () => api.get("/shopee/status"),
  shopeeSaveCredentials: (partner_id, partner_key) =>
    api.post("/shopee/credentials", { partner_id, partner_key }),
  shopeeAuthorizeUrl: () => api.get("/shopee/authorize-url"),
  shopeeSyncCategories: (apply_to_bling = true) =>
    api.post("/shopee/categories/sync", { apply_to_bling }),
  shopeeSyncStatus: () => api.get("/shopee/categories/sync/status"),
  shopeeMappings: (status = "", limit = 50) =>
    api.get("/shopee/mappings", { params: { status, limit } }),
  shopeeRunValidation: (limit = 1000, apply_to_bling = true) =>
    api.post("/shopee/validation/run", { limit, apply_to_bling }),
  shopeeSearchCategories: (q = "", limit = 30) =>
    api.get("/shopee/categories/search", { params: { q, limit } }),
  shopeeSetManualMapping: (bling_category_id, shopee_category_id) =>
    api.post("/shopee/mappings/manual", { bling_category_id, shopee_category_id, apply_to_bling: true }),
  shopeeValidationStatus: () => api.get("/shopee/validation/status"),
  shopeeValidationProducts: (status = "BLOCKED", limit = 100) =>
    api.get("/shopee/validation/products", { params: { status, limit } }),

  setJohnDropCreds: (username, password) =>
    api.post("/settings/johndrop", { username, password }),
  getJohnDropStatus: () => api.get("/settings/johndrop"),

  robotStart: (max_products, dry_run) =>
    api.post("/robot/start", { max_products, dry_run }),
  robotStop: () => api.post("/robot/stop"),
  robotStatus: () => api.get("/robot/status"),
  robotLogs: (limit = 100) => api.get(`/robot/logs?limit=${limit}`),
  robotLogsClear: () => api.post("/robot/logs/clear"),
};
