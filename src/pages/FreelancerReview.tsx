import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiError, getProject, getRequirements, postReview, sendToClient } from "../api/client";
import type {
  FreelancerDecision,
  ProjectDetail,
  ProjectRequirementsResponse,
  Requirement,
  RequirementPriority,
  RequirementStatus,
  ReviewAnswer,
  ReviewEdit,
  SendResponse,
} from "../types/api";

const PRIORITIES: RequirementPriority[] = ["must", "should", "could", "wont"];
const STATUSES: RequirementStatus[] = ["clear", "needs_clarification", "draft", "deferred"];
// Statuses in which the backend accepts POST /review.
const EDITABLE = new Set(["ready_for_review", "changes_requested", "approved_locked"]);

type Filter = "all" | "needs_clarification" | "changed";

interface Draft {
  text: string;
  priority: RequirementPriority;
  status: RequirementStatus;
  answers: Record<number, string>; // question_index -> answer typed in this session
}

const label = (s: string) => s.replace(/_/g, " ");

/** The backend stores an answer as the assumption "<question> -> <answer>". */
function previousAnswer(req: Requirement, question: string): string | null {
  const prefix = `${question} -> `;
  const hit = [...req.assumptions].reverse().find((a) => a.startsWith(prefix));
  return hit ? hit.slice(prefix.length) : null;
}

function draftOf(req: Requirement): Draft {
  return { text: req.text, priority: req.priority, status: req.status, answers: {} };
}

function isChanged(req: Requirement, d: Draft): boolean {
  return (
    d.text.trim() !== req.text ||
    d.priority !== req.priority ||
    d.status !== req.status ||
    Object.values(d.answers).some((a) => a.trim() !== "")
  );
}

export default function FreelancerReview() {
  const { id = "" } = useParams();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [data, setData] = useState<ProjectRequirementsResponse | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [filter, setFilter] = useState<Filter>("all");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<SendResponse | null>(null);

  const load = useCallback(async () => {
    const p = await getProject(id);
    setProject(p);
    if (p.status === "processing" || p.status === "failed") {
      setData(null);
      return;
    }
    const r = await getRequirements(id);
    setData(r);
    setDrafts(Object.fromEntries(r.requirements.map((q) => [q.id, draftOf(q)])));
  }, [id]);

  useEffect(() => {
    load().catch((err) =>
      setError(err instanceof ApiError ? err.message : "Could not load the project."),
    );
  }, [load]);

  const editable = !!project && EDITABLE.has(project.status) && !sent;
  const reqs = data?.requirements ?? [];

  const changedIds = useMemo(
    () => reqs.filter((r) => drafts[r.id] && isChanged(r, drafts[r.id])).map((r) => r.id),
    [reqs, drafts],
  );
  const openCount = reqs.filter((r) => (drafts[r.id]?.status ?? r.status) === "needs_clarification").length;

  const shown = reqs.filter((r) => {
    if (filter === "needs_clarification") return r.status === "needs_clarification";
    if (filter === "changed") return changedIds.includes(r.id);
    return true;
  });

  function update(reqId: string, patch: Partial<Draft>) {
    setDrafts((prev) => ({ ...prev, [reqId]: { ...prev[reqId], ...patch } }));
  }

  function setAnswer(req: Requirement, index: number, value: string) {
    const d = drafts[req.id];
    const answers = { ...d.answers, [index]: value };
    // Once every open question has an answer, a "needs clarification" item becomes clear,
    // unless the freelancer already picked another status by hand.
    const allAnswered = req.clarifying_questions.every(
      (q, i) => (answers[i] ?? "").trim() !== "" || previousAnswer(req, q) !== null,
    );
    let status = d.status;
    if (req.status === "needs_clarification" && d.status === req.status && allAnswered) status = "clear";
    if (req.status === "needs_clarification" && d.status === "clear" && !allAnswered) status = req.status;
    update(req.id, { answers, status });
  }

  function buildReview(decision: FreelancerDecision) {
    const edits: ReviewEdit[] = [];
    const answers: ReviewAnswer[] = [];
    for (const r of reqs) {
      const d = drafts[r.id];
      if (!d) continue;
      const edit: ReviewEdit = { req_id: r.id };
      if (d.text.trim() && d.text.trim() !== r.text) edit.text = d.text.trim();
      if (d.priority !== r.priority) edit.priority = d.priority;
      if (d.status !== r.status) edit.status = d.status;
      if (Object.keys(edit).length > 1) edits.push(edit);
      for (const [idx, a] of Object.entries(d.answers)) {
        if (a.trim()) answers.push({ req_id: r.id, question_index: Number(idx), answer: a.trim() });
      }
    }
    return { version: data!.version, edits, answers, freelancer_decision: decision };
  }

  async function save() {
    if (!data) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await postReview(id, buildReview("revise"));
      await load();
      setNotice(`Saved as version ${res.version}.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save your changes.");
    } finally {
      setBusy(false);
    }
  }

  async function saveAndSend() {
    if (!data || !project) return;
    if (
      openCount > 0 &&
      !window.confirm(
        `${openCount} requirement(s) still need clarification. Their questions will be shown to the client. Send anyway?`,
      )
    ) {
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      // The backend only sends from ready_for_review; a review saves the edits and moves
      // changes_requested / approved_locked projects back there.
      if (changedIds.length > 0 || project.status !== "ready_for_review") {
        await postReview(id, buildReview("ready_to_send"));
      }
      const res = await sendToClient(id);
      setSent(res);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not send to the client.");
    } finally {
      setBusy(false);
    }
  }

  const clientLink = sent ? `${window.location.origin}${sent.client_url}` : null;

  return (
    <main className="review-page">
      <section className="card">
        <p className="muted">
          <Link to={`/projects/${id}`}>← Project overview</Link>
        </p>
        <h1 className="page-title">Review requirements</h1>
        <p className="page-subtitle">
          {project?.name ?? "…"}
          {data && ` · version ${data.version} · ${label(project?.status ?? "")}`}
        </p>

        {error && (
          <div role="alert" className="alert alert-error">
            {error}
          </div>
        )}
        {notice && (
          <div role="status" className="alert alert-success">
            {notice}
          </div>
        )}
        {clientLink && (
          <div role="status" className="alert alert-success">
            Sent to the client as version {sent!.version}. Share this link with them:
            <div className="link-row">
              <code>{clientLink}</code>
              <button type="button" className="btn btn-secondary" onClick={() => navigator.clipboard?.writeText(clientLink)}>
                Copy
              </button>
            </div>
          </div>
        )}
        {project && (project.status === "processing" || project.status === "failed") && (
          <div className="alert alert-warning">
            Requirements are not ready yet (status: {label(project.status)}).{" "}
            <Link to={`/projects/${id}`}>Back to the project</Link>
          </div>
        )}
        {project && !editable && !sent && data && (
          <div className="alert alert-warning">
            This version is {label(project.status)} and can no longer be edited.
          </div>
        )}

        {data && (
          <>
            <div className="stat-grid">
              <div className="stat-box">
                <div className="stat-label">Requirements</div>
                <div className="stat-value">{reqs.length}</div>
              </div>
              <div className="stat-box">
                <div className="stat-label">Need clarification</div>
                <div className="stat-value">{openCount}</div>
              </div>
              <div className="stat-box">
                <div className="stat-label">Unsaved changes</div>
                <div className="stat-value">{changedIds.length}</div>
              </div>
            </div>
            <h2 className="section-title">Summary</h2>
            <p>{data.summary}</p>
          </>
        )}
      </section>

      {data && (
        <section className="card">
          <div className="filter-row" role="group" aria-label="Filter requirements">
            {(
              [
                ["all", `All (${reqs.length})`],
                ["needs_clarification", `Needs clarification (${reqs.filter((r) => r.status === "needs_clarification").length})`],
                ["changed", `Changed (${changedIds.length})`],
              ] as [Filter, string][]
            ).map(([key, text]) => (
              <button
                key={key}
                type="button"
                className={filter === key ? "chip chip--active" : "chip"}
                aria-pressed={filter === key}
                onClick={() => setFilter(key)}
              >
                {text}
              </button>
            ))}
          </div>

          {shown.length === 0 && <p className="muted">Nothing to show for this filter.</p>}

          <ol className="chunk-list">
            {shown.map((r) => {
              const d = drafts[r.id] ?? draftOf(r);
              const changed = changedIds.includes(r.id);
              return (
                <li key={r.id} className={changed ? "chunk-item req-item req-item--changed" : "chunk-item req-item"}>
                  <div className="chunk-meta">
                    <span className="chunk-id">{r.id}</span>
                    {r.source_ref && <span className="badge badge-neutral">{r.source_ref}</span>}
                    <span className="badge">{label(r.type)}</span>
                    <span className="badge">verify: {label(r.verification_method)}</span>
                    {changed && <span className="badge badge-warning">edited</span>}
                  </div>

                  <label className="field-label" htmlFor={`text-${r.id}`}>
                    Requirement
                  </label>
                  <textarea
                    id={`text-${r.id}`}
                    className="text-area"
                    rows={2}
                    value={d.text}
                    disabled={!editable || busy}
                    onChange={(e) => update(r.id, { text: e.target.value })}
                  />

                  <div className="req-controls">
                    <label>
                      <span className="field-label">Priority</span>
                      <select
                        className="select-input"
                        value={d.priority}
                        disabled={!editable || busy}
                        onChange={(e) => update(r.id, { priority: e.target.value as RequirementPriority })}
                      >
                        {PRIORITIES.map((p) => (
                          <option key={p} value={p}>
                            {p}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      <span className="field-label">Status</span>
                      <select
                        className="select-input"
                        value={d.status}
                        disabled={!editable || busy}
                        onChange={(e) => update(r.id, { status: e.target.value as RequirementStatus })}
                      >
                        {STATUSES.map((s) => (
                          <option key={s} value={s}>
                            {label(s)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>

                  <details className="source-box">
                    <summary>Source in the document ({r.chunk_id})</summary>
                    <div className="chunk-text">“{r.source_quote}”</div>
                  </details>

                  {r.ambiguities.length > 0 && (
                    <div className="muted">Unclear: {r.ambiguities.join(" · ")}</div>
                  )}

                  {r.clarifying_questions.length > 0 && (
                    <div className="qa-list">
                      {r.clarifying_questions.map((q, i) => {
                        const prev = previousAnswer(r, q);
                        return (
                          <label key={i} className="qa-item">
                            <span className="qa-question">{q}</span>
                            {prev && <span className="muted">Answered: {prev}</span>}
                            <input
                              className="select-input"
                              type="text"
                              placeholder={prev ? "Change the answer…" : "Answer it yourself, or leave it for the client"}
                              value={d.answers[i] ?? ""}
                              disabled={!editable || busy}
                              onChange={(e) => setAnswer(r, i, e.target.value)}
                            />
                          </label>
                        );
                      })}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        </section>
      )}

      {data && editable && (
        <div className="review-bar">
          <span className="muted">
            {changedIds.length === 0 ? "No unsaved changes" : `${changedIds.length} requirement(s) changed`}
          </span>
          <div className="review-bar-actions">
            <button type="button" className="btn btn-secondary" disabled={busy || changedIds.length === 0} onClick={save}>
              Save changes
            </button>
            <button type="button" className="btn btn-primary" disabled={busy} onClick={saveAndSend}>
              {busy ? "Working…" : changedIds.length ? "Save & send to client" : "Send to client"}
            </button>
          </div>
        </div>
      )}
    </main>
  );
}
