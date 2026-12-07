import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiError, getProject, getRequirements } from "../api/client";
import type { ProjectDetail, ProjectProgress, ProjectRequirementsResponse } from "../types/api";

const POLL_MS = 2000;
const CACHE_HIT = "Loaded the saved extraction";

function progressText(p: ProjectProgress | null | undefined): string {
  if (!p) return "Preparing the document…";
  if (p.stage === "extracting") return `Extracting requirements: part ${p.done} of ${p.total} done`;
  if (p.stage === "rechecking") return `Re-checking ${p.total} part(s) with missed requirement IDs: ${p.done} done`;
  return "Writing the overall summary…";
}

/** 0-100. Extraction is most of the work; re-checking and the summary are the last 10%. */
function progressPercent(p: ProjectProgress | null | undefined): number {
  if (!p || p.total === 0) return 2;
  if (p.stage === "extracting") return Math.max(2, Math.round((p.done / p.total) * 90));
  if (p.stage === "rechecking") return 90 + Math.round((p.done / p.total) * 5);
  return 97;
}

function useElapsedSeconds(since: string | undefined, running: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [running]);
  if (!since) return 0;
  return Math.max(0, Math.round((now - Date.parse(since)) / 1000));
}

export default function ProjectStatus() {
  const { id = "" } = useParams();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [reqs, setReqs] = useState<ProjectRequirementsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Poll the project while the Summarizer is still working.
  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function poll() {
      try {
        const p = await getProject(id);
        if (stop) return;
        setProject(p);
        if (p.status === "processing") {
          timer = setTimeout(poll, POLL_MS);
        } else if (p.status !== "failed") {
          const r = await getRequirements(id);
          if (!stop) setReqs(r);
        }
      } catch (err) {
        if (!stop) setError(err instanceof ApiError ? err.message : "Could not load the project.");
      }
    }
    poll();
    return () => {
      stop = true;
      if (timer) clearTimeout(timer);
    };
  }, [id]);

  const failure = project?.warnings.find((w) => w.startsWith("Requirement extraction failed"));
  const cacheHit = project?.warnings.find((w) => w.startsWith(CACHE_HIT));
  const processing = project?.status === "processing";
  const elapsed = useElapsedSeconds(project?.created_at, processing);
  const percent = progressPercent(project?.progress);

  return (
    <main>
      <section className="card">
        <h1 className="page-title">{project?.name ?? "Project"}</h1>
        {error && (
          <div role="alert" className="alert alert-error">
            {error}
          </div>
        )}
        {project && (
          <div className="stat-grid">
            <div className="stat-box">
              <div className="stat-label">Status</div>
              <div className="stat-value">{project.status.replace(/_/g, " ")}</div>
            </div>
            <div className="stat-box">
              <div className="stat-label">Version</div>
              <div className="stat-value">{project.current_version}</div>
            </div>
            <div className="stat-box">
              <div className="stat-label">Requirements</div>
              <div className="stat-value">{reqs ? reqs.requirements.length : "…"}</div>
            </div>
          </div>
        )}
        {processing && (
          <div className="progress-block" aria-live="polite">
            <div className="progress-head">
              <span>{progressText(project?.progress)}</span>
              <span className="muted">{elapsed}s</span>
            </div>
            <div
              className="progress-track"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent}
              aria-label="Extraction progress"
            >
              <div className="progress-fill" style={{ width: `${percent}%` }} />
            </div>
            <p className="muted">
              The document is sent to the LLM in parts, several at a time. This page updates by itself.
            </p>
          </div>
        )}
        {cacheHit && <div className="alert alert-success">{cacheHit}</div>}
        {reqs && project && project.status !== "superseded" && (
          <div className="actions-row">
            <Link className="btn btn-primary" to={`/projects/${id}/review`}>
              {project.status === "sent_to_client" ? "View sent version" : "Review & edit requirements →"}
            </Link>
          </div>
        )}
        {project?.status === "failed" && (
          <div role="alert" className="alert alert-error">
            {failure ?? "Requirement extraction failed."}
          </div>
        )}
      </section>

      {reqs && (
        <section className="card">
          <h2 className="section-title">Summary</h2>
          <p>{reqs.summary}</p>
          {reqs.assumptions.length > 0 && (
            <>
              <h3 className="subsection-title">Assumptions</h3>
              <ul>
                {reqs.assumptions.map((a, i) => (
                  <li key={i}>{a}</li>
                ))}
              </ul>
            </>
          )}

          <h3 className="subsection-title">Requirements ({reqs.requirements.length})</h3>
          <ol className="chunk-list">
            {reqs.requirements.map((r) => (
              <li key={r.id} className="chunk-item">
                <div className="chunk-meta">
                  <span className="chunk-id">{r.id}</span>
                  {r.source_ref && <span className="badge badge-neutral">{r.source_ref}</span>}
                  <span className="badge">{r.type.replace("_", "-")}</span>
                  <span className="badge">{r.priority}</span>
                  {r.status === "needs_clarification" && (
                    <span className="badge badge-warning">needs clarification</span>
                  )}
                  <span>{r.chunk_id}</span>
                </div>
                <div>
                  <strong>{r.text}</strong>
                </div>
                <div className="chunk-text">“{r.source_quote}”</div>
                {r.clarifying_questions.length > 0 && (
                  <ul>
                    {r.clarifying_questions.map((q, i) => (
                      <li key={i}>{q}</li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ol>
        </section>
      )}
    </main>
  );
}
