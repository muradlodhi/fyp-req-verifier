import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { listProjects, retryProject } from "../api/client";
import type { ProjectStatus, ProjectSummary } from "../types/api";
import { Chip } from "../components/requirements/RequirementRow";
import { ErrorPanel } from "../components/ErrorPanel";
import { useToast } from "../components/Toast";
import { friendlyError, type FriendlyError } from "../lib/errors";
import { PROJECT_STATUS, SOURCE_TYPE, relativeTime } from "../lib/status";
import { plural } from "../components/requirements/logic";

type Filter = "all" | "active" | "review" | "client" | "done" | "failed";

const FILTERS: { key: Filter; label: string; match: (s: ProjectStatus) => boolean }[] = [
  { key: "all", label: "All", match: () => true },
  { key: "active", label: "Extracting", match: (s) => s === "processing" },
  { key: "review", label: "Needs review", match: (s) => s === "ready_for_review" || s === "changes_requested" },
  { key: "client", label: "With client", match: (s) => s === "sent_to_client" },
  { key: "done", label: "Approved", match: (s) => s === "approved_locked" || s === "superseded" },
  { key: "failed", label: "Failed", match: (s) => s === "failed" },
];

const POLL_MS = 5000;

/** Where a row's main button leads, and what it says. */
function primaryAction(p: ProjectSummary): { label: string; to: string } {
  if (p.status === "ready_for_review" || p.status === "changes_requested") {
    return { label: "Review", to: `/projects/${p.project_id}/review` };
  }
  if (p.status === "processing") return { label: "View progress", to: `/projects/${p.project_id}` };
  return { label: "Open", to: `/projects/${p.project_id}` };
}

export default function Projects() {
  const navigate = useNavigate();
  const toast = useToast();
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [error, setError] = useState<FriendlyError | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [search, setSearch] = useState("");
  const [retrying, setRetrying] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await listProjects();
      setProjects(res.projects);
      setError(null);
    } catch (err) {
      setError(friendlyError(err, "Could not load your projects."));
    }
  }, []);

  useEffect(() => {
    document.title = "Projects · Requirement Verification Tool";
    void load();
  }, [load]);

  // Keep the list fresh while something is still extracting.
  const anyProcessing = projects?.some((p) => p.status === "processing") ?? false;
  useEffect(() => {
    if (!anyProcessing) return;
    const t = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(t);
  }, [anyProcessing, load]);

  const counts = useMemo(() => {
    const c = Object.fromEntries(FILTERS.map((f) => [f.key, 0])) as Record<Filter, number>;
    for (const p of projects ?? []) for (const f of FILTERS) if (f.match(p.status)) c[f.key] += 1;
    return c;
  }, [projects]);

  const visible = useMemo(() => {
    const f = FILTERS.find((x) => x.key === filter)!;
    const q = search.trim().toLowerCase();
    return (projects ?? []).filter((p) => f.match(p.status) && (!q || p.name.toLowerCase().includes(q)));
  }, [projects, filter, search]);

  async function retry(p: ProjectSummary) {
    setRetrying(p.project_id);
    try {
      await retryProject(p.project_id);
      toast(`Extraction restarted for “${p.name}”.`, { tone: "success" });
      navigate(`/projects/${p.project_id}`);
    } catch (err) {
      const f = friendlyError(err);
      toast(`${f.title}. ${f.detail}`, { tone: "error" });
    } finally {
      setRetrying(null);
    }
  }

  return (
    <main>
      <div className="page-head">
        <div>
          <h1 className="page-title">Projects</h1>
          <p className="page-subtitle">Every document you've uploaded, with where it is in the review process.</p>
        </div>
        <Link to="/new" className="btn btn-primary">
          + New project
        </Link>
      </div>

      {error && <ErrorPanel error={error} onRetry={() => void load()} />}

      {!projects && !error && (
        <div className="project-list" aria-busy="true" aria-label="Loading projects">
          {[0, 1, 2].map((i) => (
            <div key={i} className="project-card project-card--skeleton">
              <div className="skeleton skeleton--line" style={{ width: "40%" }} />
              <div className="skeleton skeleton--line skeleton--short" style={{ width: "25%" }} />
            </div>
          ))}
        </div>
      )}

      {projects && projects.length === 0 && (
        <section className="empty-state">
          <div className="empty-state__art" aria-hidden="true">
            📄
          </div>
          <h2 className="section-title">No projects yet</h2>
          <p className="muted">Upload a client brief or an SRS and the AI will pull out the requirements for you.</p>
          <Link to="/new" className="btn btn-primary">
            Upload your first document
          </Link>
        </section>
      )}

      {projects && projects.length > 0 && (
        <>
          <div className="project-tools">
            <div className="count-chips" role="group" aria-label="Filter by status">
              {FILTERS.filter((f) => f.key === "all" || counts[f.key] > 0).map((f) => (
                <button
                  key={f.key}
                  type="button"
                  className={filter === f.key ? "chip chip--active" : "chip"}
                  aria-pressed={filter === f.key}
                  onClick={() => setFilter(f.key)}
                >
                  {f.label} ({counts[f.key]})
                </button>
              ))}
            </div>
            <label className="visually-hidden" htmlFor="project-search">
              Search projects
            </label>
            <input
              id="project-search"
              type="search"
              className="select-input project-tools__search"
              placeholder="Search by name"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>

          {visible.length === 0 ? (
            <div className="list-message">
              <p>No projects match.</p>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                onClick={() => {
                  setFilter("all");
                  setSearch("");
                }}
              >
                Clear filters
              </button>
            </div>
          ) : (
            <ul className="project-list">
              {visible.map((p) => {
                const st = PROJECT_STATUS[p.status];
                const action = primaryAction(p);
                return (
                  <li key={p.project_id} className={`project-card project-card--${p.status}`}>
                    <Link to={`/projects/${p.project_id}`} className="project-card__main">
                      <span className="project-card__icon" aria-hidden="true">
                        {p.name.slice(0, 1).toUpperCase()}
                      </span>
                      <span className="project-card__titles">
                        <span className="project-card__name">{p.name}</span>
                        <span className="project-card__meta">
                          {SOURCE_TYPE[p.source_type]?.label ?? p.source_type} · uploaded{" "}
                          <time dateTime={p.created_at} title={new Date(p.created_at).toLocaleString()}>
                            {relativeTime(p.created_at)}
                          </time>
                          {p.current_version > 0 &&
                            ` · v${p.current_version} · ${plural(p.requirement_count, "requirement", "requirements")}`}
                        </span>
                      </span>
                    </Link>
                    <span className="project-card__side">
                      {p.status === "processing" && <span className="spinner" aria-hidden="true" />}
                      <Chip label={st.label} tone={st.tone} />
                      {p.status === "failed" ? (
                        <button
                          type="button"
                          className="btn btn-secondary btn-small"
                          disabled={retrying === p.project_id}
                          onClick={() => void retry(p)}
                        >
                          {retrying === p.project_id ? "Retrying…" : "↻ Retry"}
                        </button>
                      ) : (
                        <Link to={action.to} className="btn btn-secondary btn-small">
                          {action.label}
                        </Link>
                      )}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </main>
  );
}
