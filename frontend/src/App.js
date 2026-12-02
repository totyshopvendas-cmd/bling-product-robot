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
import DropperRobot from "@/pages/DropperRobot";
import ShopeeRobot from "@/pages/ShopeeRobot";
import Logs from "@/pages/Logs";
import Settings from "@/pages/Settings";
import BlingEnrichment from "@/pages/BlingEnrichment";
import BlingBulkEnrich from "@/pages/BlingBulkEnrich";
import StockSync from "@/pages/StockSync";
import JohnDropExport from "@/pages/JohnDropExport";
import CategoryMapping from "@/pages/CategoryMapping";
import SocialSettings from "@/pages/SocialSettings";
import CreateAd from "@/pages/CreateAd";
import Schedule from "@/pages/Schedule";
import Onboarding from "@/pages/Onboarding";
import EnrichmentProgress from "@/pages/EnrichmentProgress";
import CoreDashboard from "@/pages/CoreDashboard";

const CORE_ONLY = process.env.REACT_APP_CORE_ONLY === "true";

function App() {
  return (
    <BrowserRouter>
      <Toaster position="top-right" richColors closeButton />
      <AuthGate>
      <Layout>
        <Routes>
          <Route path="/" element={CORE_ONLY ? <CoreDashboard /> : <Dashboard />} />
          <Route path="/painel-core" element={<CoreDashboard />} />
          <Route path="/limpeza" element={<TitleCleaner />} />
          <Route path="/precos" element={<Pricing />} />
          <Route path="/robo" element={<Robot />} />
          <Route path="/dropper" element={<DropperRobot />} />
          <Route path="/shopee" element={<ShopeeRobot />} />
          <Route path="/logs" element={<Logs />} />
          <Route path="/bling" element={<BlingEnrichment />} />
          <Route path="/bling-lote" element={<BlingBulkEnrich />} />
          <Route path="/estoque-sync" element={<StockSync />} />
          <Route path="/exportar-jonhdrop" element={<JohnDropExport />} />
          <Route path="/categorias-multiloja" element={<CategoryMapping />} />
          <Route path="/redes-sociais" element={<SocialSettings />} />
          <Route path="/criar-anuncio" element={<CreateAd />} />
          <Route path="/agenda" element={<Schedule />} />
          <Route path="/setup-redes" element={<Onboarding />} />
          <Route path="/progresso" element={<EnrichmentProgress />} />
          <Route path="/configuracoes" element={<Settings />} />
        </Routes>
      </Layout>
      </AuthGate>
    </BrowserRouter>
  );
}

export default App;
