import { BrowserRouter, Route, Routes } from "react-router-dom";
import UploadBrief from "./pages/UploadBrief";
import ProjectStatus from "./pages/ProjectStatus";
import FreelancerReview from "./pages/FreelancerReview";
import ClientReview from "./pages/ClientReview";
import AuditUpload from "./pages/AuditUpload";
import AuditReport from "./pages/AuditReport";

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<UploadBrief />} />
        <Route path="/projects/:id" element={<ProjectStatus />} />
        <Route path="/projects/:id/review" element={<FreelancerReview />} />
        <Route path="/review/:token" element={<ClientReview />} />
        <Route path="/projects/:id/audit" element={<AuditUpload />} />
        <Route path="/projects/:id/audit/:jobId" element={<AuditReport />} />
      </Routes>
    </BrowserRouter>
  );
}