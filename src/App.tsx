import { BrowserRouter, Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import Projects from "./pages/Projects";
import UploadBrief from "./pages/UploadBrief";
import ProjectStatus from "./pages/ProjectStatus";
import FreelancerReview from "./pages/FreelancerReview";
import ClientReview from "./pages/ClientReview";
import AuditUpload from "./pages/AuditUpload";
import AuditReport from "./pages/AuditReport";
import { ToastProvider } from "./components/Toast";
import { Logo } from "./components/Logo";
import { useTheme, type ThemeChoice } from "./lib/theme";

const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === "true";

const THEME_NEXT: Record<ThemeChoice, ThemeChoice> = { system: "light", light: "dark", dark: "system" };
const THEME_ICON: Record<ThemeChoice, string> = { system: "◐", light: "☀", dark: "☾" };
const THEME_LABEL: Record<ThemeChoice, string> = { system: "System theme", light: "Light theme", dark: "Dark theme" };

function ThemeToggle() {
  const [theme, setTheme] = useTheme();
  return (
    <button
      type="button"
      className="icon-button"
      onClick={() => setTheme(THEME_NEXT[theme])}
      title={`${THEME_LABEL[theme]} (click to change)`}
      aria-label={`${THEME_LABEL[theme]}. Switch to ${THEME_LABEL[THEME_NEXT[theme]].toLowerCase()}`}
    >
      <span aria-hidden="true">{THEME_ICON[theme]}</span>
    </button>
  );
}

function Shell() {
  // Clients open /review/<token>: they get a clean page without the freelancer navigation.
  const isClient = useLocation().pathname.startsWith("/review/");
  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          {isClient ? (
            <span className="brand">
              <Logo className="brand-mark" />
              <span className="brand-name">Requirement review</span>
            </span>
          ) : (
            <Link to="/" className="brand">
              <Logo className="brand-mark" />
              <span className="brand-name">Requirement Verification Tool</span>
            </Link>
          )}
          <nav className="topnav" aria-label="Main">
            {!isClient && (
              <>
                <NavLink to="/" end className="topnav__link">
                  Projects
                </NavLink>
                <NavLink to="/new" className="btn btn-primary btn-small topnav__cta">
                  + New project
                </NavLink>
              </>
            )}
            {!isClient && (
              <span
                className={USE_MOCKS ? "mode-pill" : "mode-pill mode-pill--live"}
                title={USE_MOCKS ? "Using sample data" : "Connected to the backend"}
              >
                <span className="mode-pill__text">{USE_MOCKS ? "Mock mode" : "Live API"}</span>
              </span>
            )}
            <ThemeToggle />
          </nav>
        </div>
      </header>

      <div className="page-wrap">
        <Routes>
          <Route path="/" element={<Projects />} />
          <Route path="/new" element={<UploadBrief />} />
          <Route path="/projects/:id" element={<ProjectStatus />} />
          <Route path="/projects/:id/review" element={<FreelancerReview />} />
          <Route path="/review/:token" element={<ClientReview />} />
          <Route path="/projects/:id/audit" element={<AuditUpload />} />
          <Route path="/projects/:id/audit/:jobId" element={<AuditReport />} />
          <Route
            path="*"
            element={
              <main className="card state-card">
                <h1 className="page-title">Page not found</h1>
                <p>This address doesn't match any page.</p>
                <Link className="btn btn-primary" to="/">
                  Go to projects
                </Link>
              </main>
            }
          />
        </Routes>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <ToastProvider>
        <Shell />
      </ToastProvider>
    </BrowserRouter>
  );
}
