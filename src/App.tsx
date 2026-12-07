import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import UploadBrief from "./pages/UploadBrief";
import ProjectStatus from "./pages/ProjectStatus";
import FreelancerReview from "./pages/FreelancerReview";
import ClientReview from "./pages/ClientReview";
import AuditUpload from "./pages/AuditUpload";
import AuditReport from "./pages/AuditReport";

const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === "true";

export default function App() {
  return (
    <BrowserRouter>
      <div className="app-shell">
        <header className="topbar">
          <div className="topbar-inner">
            <Link to="/" className="brand">
              <span className="brand-mark">RV</span>
              <span>Requirement Verification Tool</span>
            </Link>
            <span className={USE_MOCKS ? "mode-pill" : "mode-pill mode-pill--live"}>
              {USE_MOCKS ? "Mock mode" : "Live API"}
            </span>
          </div>
        </header>

        <div className="page-wrap">
          <Routes>
            <Route path="/" element={<UploadBrief />} />
            <Route path="/projects/:id" element={<ProjectStatus />} />
            <Route path="/projects/:id/review" element={<FreelancerReview />} />
            <Route path="/review/:token" element={<ClientReview />} />
            <Route path="/projects/:id/audit" element={<AuditUpload />} />
            <Route path="/projects/:id/audit/:jobId" element={<AuditReport />} />
          </Routes>
        </div>
      </div>
    </BrowserRouter>
  );
}
