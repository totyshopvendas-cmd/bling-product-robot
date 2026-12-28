import "@/App.css";
import "@/index.css";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { Toaster } from "sonner";
import Layout from "@/components/Layout";
import AuthGate from "@/components/AuthGate";
import Dashboard from "@/pages/Dashboard";
import TitleCleaner from "@/pages/TitleCleaner";
import Pricing from "@/pages/Pricing";
import Robot from "@/pages/Robot";
import Logs from "@/pages/Logs";
import Settings from "@/pages/Settings";
import BlingEnrichment from "@/pages/BlingEnrichment";
import BlingBulkEnrich from "@/pages/BlingBulkEnrich";
import StockSync from "@/pages/StockSync";
import CategoryMapping from "@/pages/CategoryMapping";
import SocialSettings from "@/pages/SocialSettings";
import CreateAd from "@/pages/CreateAd";
import Schedule from "@/pages/Schedule";
import Onboarding from "@/pages/Onboarding";
import EnrichmentProgress from "@/pages/EnrichmentProgress";
import ShopeeExportGuard from "@/pages/ShopeeExportGuard";
import MagaluExport from "@/pages/MagaluExport";
import SupplierAudit from "@/pages/SupplierAudit";
import BlingAudit from "@/pages/BlingAudit";
import VariationAnalyzer from "@/pages/VariationAnalyzer";
import ExportAudit from "@/pages/ExportAudit";
import ProductExports from "@/pages/ProductExports";

function App() {
  return (
    <BrowserRouter>
      <Toaster position="top-right" richColors closeButton />
      <AuthGate>
      <Layout>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/limpeza" element={<TitleCleaner />} />
          <Route path="/precos" element={<Pricing />} />
          <Route path="/robo" element={<Robot />} />
          <Route path="/logs" element={<Logs />} />
          <Route path="/bling" element={<BlingEnrichment />} />
          <Route path="/bling-lote" element={<BlingBulkEnrich />} />
          <Route path="/estoque-sync" element={<StockSync />} />
          <Route path="/categorias-multiloja" element={<CategoryMapping />} />
          <Route path="/redes-sociais" element={<SocialSettings />} />
          <Route path="/criar-anuncio" element={<CreateAd />} />
          <Route path="/agenda" element={<Schedule />} />
          <Route path="/setup-redes" element={<Onboarding />} />
          <Route path="/progresso" element={<EnrichmentProgress />} />
          <Route path="/magalu" element={<MagaluExport />} />
          <Route path="/estoque-zero" element={<SupplierAudit key="stock" kind="stock" />} />
          <Route path="/imagens-repetidas" element={<SupplierAudit key="images" kind="images" />} />
          <Route path="/auditoria-bling" element={<BlingAudit />} />
          <Route path="/variacoes" element={<VariationAnalyzer />} />
          <Route path="/auditoria-exportacao" element={<ExportAudit />} />
          <Route path="/exportar-produtos" element={<ProductExports />} />
          <Route path="/shopee-export" element={<ShopeeExportGuard />} />
          <Route path="/configuracoes" element={<Settings />} />
        </Routes>
      </Layout>
      </AuthGate>
    </BrowserRouter>
  );
}

export default App;
