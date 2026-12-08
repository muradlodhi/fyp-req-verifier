import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { getProject, getRequirements, retryProject } from "../api/client";
import type { ProjectDetail, ProjectProgress, ProjectRequirementsResponse } from "../types/api";
import { Chip } from "../components/requirements/RequirementRow";
import { ErrorPanel } from "../components/ErrorPanel";
import { useToast } from "../components/Toast";
import { friendlyError, type FriendlyError } from "../lib/errors";
import { PROJECT_STATUS, SOURCE_TYPE, formatDuration, relativeTime } from "../lib/status";

const POLL_MS = 2000;
const MAX_POLL_MS = 15000;
const STALL_MS = 3 * 60_000;
const SLOW_MS = 30 * 60_000;
const CACHE_HIT = "Loaded the saved extraction";
const TITLE = "Requirement Verification Tool";

type StepState = "done" | "current" | "todo";
interface Step {
  key: string;
  label: string;
  detail?: string;
  state: StepState;
}

/** The pipeline as the user sees it, built from the server's stage + counters. */
function buildSteps(project: ProjectDetail | null): Step[] {
  const status = project?.status;
  const p = project?.progress;
  const finished = !!status && status !== "processing" && status !== "failed";
  const order = ["upload", "queued", "extracting", "rechecking", "summarizing", "ready"];
  // Which step is running now.
  let current = "extracting";
  if (finished) current = "end";
  else if (!p) current = "extracting";
  else current = p.stage;
  const idx = current === "end" ? order.length : order.indexOf(current);

  const state = (key: string): StepState => {
    const i = order.indexOf(key);
    if (i < idx) return "done";
    return i === idx ? "current" : "todo";
  };
  const steps: Step[] = [
    { key: "upload", label: "Uploaded", state: "done" },
    {
      key: "extracting",
      label: "Reading the document",
      detail: p?.stage === "extracting" && p.total > 0 ? `part ${Math.min(p.done + 1, p.total)} of ${p.total}` : undefined,
      state: state("extracting"),
    },
    {
      key: "rechecking",
      label: "Double-checking missed IDs",
      detail: p?.stage === "rechecking" && p.total > 0 ? `${p.done} of ${p.total}` : undefined,
      state: state("rechecking"),
    },
    { key: "summarizing", label: "Writing the summary", state: state("summarizing") },
    { key: "ready", label: "Ready for review", state: finished ? "done" : "todo" },
  ];
  if (p?.stage === "queued") {
    steps.splice(1, 0, {
      key: "queued",
      label: "Waiting in line",
      detail: "another document is being processed",
      state: "current",
    });
  }
  if (status === "failed") {
    // Mark the first unfinished step as the one that failed.
    const s = steps.find((x) => x.state !== "done");
    if (s) s.state = "current";
  }
  return steps;
}

/** 0-100. Extraction is most of the work; re-checking and the summary are the last 10%. */
function progressPercent(p: ProjectProgress | null | undefined): number {
  if (!p || p.stage === "queued" || p.total === 0) return 2;
  if (p.stage === "extracting") return Math.max(3, Math.round((p.done / p.total) * 90));
  if (p.stage === "rechecking") return 90 + Math.round((p.done / p.total) * 5);
  return 97;
}

function useNow(running: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [running]);
  return now;
}

const canNotify = typeof window !== "undefined" && "Notification" in window;

export default function ProjectStatus() {
  const { id = "" } = useParams();
  const toast = useToast();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [reqs, setReqs] = useState<ProjectRequirementsResponse | null>(null);
  const [loadError, setLoadError] = useState<FriendlyError | null>(null);
  const [reconnecting, setReconnecting] = useState(false);
  const [pollKey, setPollKey] = useState(0);
  const [retrying, setRetrying] = useState(false);
  const [notify, setNotify] = useState(canNotify && Notification.permission === "granted");

  // Progress bookkeeping for the time estimate and stall detection.
  const startedAt = useRef<number | null>(null);
  const lastChange = useRef<{ key: string; at: number }>({ key: "", at: Date.now() });
  const rate = useRef<{ at: number; done: number } | null>(null);
  const wasProcessing = useRef(false);

  // Poll while the Summarizer is working. Network hiccups back off instead of giving up.
  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = POLL_MS;
    async function poll() {
      try {
        const p = await getProject(id);
        if (stop) return;
        setProject(p);
        setLoadError(null);
        setReconnecting(false);
        delay = POLL_MS;
        if (p.status === "processing") {
          wasProcessing.current = true;
          const now = Date.now();
          if (startedAt.current === null) {
            // Retries keep the original created_at; don't count days-old time as "elapsed".
            const created = Date.parse(p.created_at);
            startedAt.current = now - created < SLOW_MS ? created : now;
          }
          const key = `${p.progress?.stage}:${p.progress?.done}:${p.progress?.total}`;
          if (key !== lastChange.current.key) lastChange.current = { key, at: now };
          if (p.progress?.stage === "extracting" && p.progress.done > 0 && !rate.current) {
            rate.current = { at: now, done: p.progress.done };
          }
          timer = setTimeout(poll, delay);
        } else if (p.status !== "failed") {
          const r = await getRequirements(id);
          if (stop) return;
          setReqs(r);
          if (wasProcessing.current) {
            wasProcessing.current = false;
            toast(`Done: ${r.requirements.length} requirements extracted.`, { tone: "success" });
            if (canNotify && Notification.permission === "granted" && document.hidden) {
              new Notification("Requirements are ready", {
                body: `${p.name}: ${r.requirements.length} requirements extracted.`,
              });
            }
          }
        } else if (wasProcessing.current) {
          wasProcessing.current = false;
          if (canNotify && Notification.permission === "granted" && document.hidden) {
            new Notification("Extraction failed", { body: `${p.name}: open the page to retry.` });
          }
        }
      } catch (err) {
        if (stop) return;
        const f = friendlyError(err, "Could not load the project.");
        if (f.title === "Can't reach the server" && wasProcessing.current) {
          // Keep trying quietly: the work continues on the server.
          setReconnecting(true);
          delay = Math.min(delay * 2, MAX_POLL_MS);
          timer = setTimeout(poll, delay);
        } else {
          setLoadError(f);
        }
      }
    }
    void poll();
    return () => {
      stop = true;
      if (timer) clearTimeout(timer);
    };
  }, [id, pollKey, toast]);

  const processing = project?.status === "processing";
  const now = useNow(processing);
  const percent = processing ? progressPercent(project?.progress) : 100;

  // Browser tab title shows progress, so the user can work in another tab.
  useEffect(() => {
    if (!project) return;
    const prefix =
      project.status === "processing"
        ? `${percent}% ·`
        : project.status === "failed"
          ? "✕ Failed ·"
          : project.status === "ready_for_review"
            ? "✓ Ready ·"
            : "";
    document.title = `${prefix} ${project.name} · ${TITLE}`.trim();
  }, [project, percent]);
  useEffect(() => () => void (document.title = TITLE), []);

  async function enableNotify() {
    if (!canNotify) return;
    const perm = await Notification.requestPermission();
    setNotify(perm === "granted");
    if (perm === "granted") toast("We'll notify you when it's done.", { tone: "success" });
    else toast("Notifications are blocked in this browser. The tab title will still update.", { tone: "info" });
  }

  async function retry() {
    setRetrying(true);
    try {
      await retryProject(id);
      startedAt.current = null;
      rate.current = null;
      lastChange.current = { key: "", at: Date.now() };
      setReqs(null);
      toast("Extraction restarted.", { tone: "success" });
      setPollKey((k) => k + 1);
    } catch (err) {
      setLoadError(friendlyError(err));
    } finally {
      setRetrying(false);
    }
  }

  const failure = project?.warnings.find((w) => w.startsWith("Requirement extraction failed"));
  const cacheHit = project?.warnings.find((w) => w.startsWith(CACHE_HIT));
  const p = project?.progress;
  const elapsedMs = processing && startedAt.current ? now - startedAt.current : 0;
  const stalled = processing && p?.stage !== "queued" && now - lastChange.current.at > STALL_MS;
  const slow = processing && elapsedMs > SLOW_MS;

  let eta: string | null = null;
  if (processing && p?.stage === "extracting" && rate.current && p.done > rate.current.done) {
    const perPart = (now - rate.current.at) / (p.done - rate.current.done);
    const left = perPart * (p.total - p.done) + 20_000; // + re-check and summary
    eta = left < 60_000 ? "less than a minute left" : `about ${Math.round(left / 60_000)} min left`;
  }

  const steps = buildSteps(project);
  const statusInfo = project ? PROJECT_STATUS[project.status] : null;

  if (!project && !loadError) {
    return (
      <main aria-busy="true" aria-label="Loading the project">
        <section className="card">
          <div className="skeleton skeleton--title" />
          <div className="skeleton skeleton--line skeleton--short" style={{ marginTop: 12 }} />
          <div className="skeleton skeleton--block" style={{ marginTop: 24 }} />
        </section>
      </main>
    );
  }

  return (
    <main>
      <p className="back-link">
        <Link to="/">← All projects</Link>
      </p>
      <section className="card">
        {project && (
          <div className="page-head page-head--tight">
            <div>
              <h1 className="page-title">{project.name}</h1>
              <p className="page-meta">
                {SOURCE_TYPE[project.source_type]?.label ?? project.source_type} · uploaded{" "}
                {relativeTime(project.created_at)}
                {project.current_version > 0 && ` · version ${project.current_version}`}
              </p>
            </div>
            {statusInfo && <Chip label={statusInfo.label} tone={statusInfo.tone} />}
          </div>
        )}

        {loadError && <ErrorPanel error={loadError} onRetry={() => setPollKey((k) => k + 1)} />}

        {project && (processing || project.status === "failed") && (
          <ol className="stepper" aria-label="Extraction steps">
            {steps.map((s) => (
              <li
                key={s.key}
                className={`stepper__step stepper__step--${s.state}${project.status === "failed" && s.state === "current" ? " stepper__step--failed" : ""}`}
                aria-current={s.state === "current" ? "step" : undefined}
              >
                <span className="stepper__dot" aria-hidden="true">
                  {s.state === "done" ? "✓" : project.status === "failed" && s.state === "current" ? "✕" : ""}
                </span>
                <span className="stepper__text">
                  <span className="stepper__label">{s.label}</span>
                  {s.detail && <span className="stepper__detail">{s.detail}</span>}
                </span>
              </li>
            ))}
          </ol>
        )}

        {processing && (
          <div className="progress-block" aria-live="polite">
            <div className="progress-head">
              <span>{percent}%</span>
              <span className="muted">
                {formatDuration(elapsedMs / 1000)} elapsed{eta ? ` · ${eta}` : ""}
              </span>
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
            <div className="progress-foot">
              <p className="muted">You can leave this page. The work continues on the server.</p>
              {canNotify && !notify && (
                <button type="button" className="link-button" onClick={() => void enableNotify()}>
                  🔔 Notify me when it's done
                </button>
              )}
              {notify && <span className="muted">🔔 You'll get a notification</span>}
            </div>
          </div>
        )}

        {reconnecting && (
          <div className="alert alert-warning" role="status">
            Lost the connection to the server. Reconnecting… (the extraction keeps running there)
          </div>
        )}
        {stalled && !slow && (
          <div className="alert alert-warning" role="status">
            No progress for a few minutes. The AI provider is probably rate-limiting us, and the server waits and retries
            on its own. You don't need to do anything.
          </div>
        )}
        {slow && (
          <div className="alert alert-warning" role="status">
            This is taking much longer than usual. Long documents on a free AI plan can take a while. If nothing changes,
            check the backend log.
          </div>
        )}

        {project?.status === "failed" && (
          <div className="stack-top">
            <ErrorPanel
              error={friendlyError(failure ?? "Requirement extraction failed.")}
              onRetry={() => void retry()}
              retryLabel="↻ Retry extraction"
              busy={retrying}
            />
          </div>
        )}

        {cacheHit && <div className="alert alert-success">{cacheHit}</div>}

        {reqs && project && (
          <>
            <div className="stat-grid stack-top">
              <div className="stat-box">
                <div className="stat-label">Requirements</div>
                <div className="stat-value">{reqs.requirements.length}</div>
              </div>
              <div className="stat-box">
                <div className="stat-label">Need clarification</div>
                <div className="stat-value">
                  {reqs.requirements.filter((r) => r.status === "needs_clarification").length}
                </div>
              </div>
              <div className="stat-box">
                <div className="stat-label">Functional</div>
                <div className="stat-value">{reqs.requirements.filter((r) => r.type === "functional").length}</div>
              </div>
              <div className="stat-box">
                <div className="stat-label">Non-functional</div>
                <div className="stat-value">
                  {reqs.requirements.filter((r) => r.type === "non_functional").length}
                </div>
              </div>
            </div>
            {project.status !== "superseded" && (
              <div className="actions-row">
                <Link className="btn btn-primary" to={`/projects/${id}/review`}>
                  {project.status === "sent_to_client" || project.status === "approved_locked"
                    ? "View requirements"
                    : "Review & edit requirements →"}
                </Link>
              </div>
            )}
          </>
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
