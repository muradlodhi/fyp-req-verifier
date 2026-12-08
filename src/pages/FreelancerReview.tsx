import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiError, getProject, getRequirements, postReview, sendToClient } from "../api/client";
import type {
  FreelancerDecision,
  ProjectDetail,
  ProjectRequirementsResponse,
  Requirement,
  RequirementPriority,
  RequirementStatus,
  RequirementType,
  ReviewAnswer,
  ReviewEdit,
  ReviewRequest,
  SendResponse,
} from "../types/api";
import { AnswerField } from "../components/requirements/AnswerField";
import { CountChips, type CountChipOption } from "../components/requirements/CountChips";
import { RequirementGroup } from "../components/requirements/RequirementGroup";
import { RequirementRow, SourceQuote, rowDomId } from "../components/requirements/RequirementRow";
import { ClampedText, StickyHeader } from "../components/requirements/StickyHeader";
import {
  PRIORITIES,
  PRIORITY_LABEL,
  STATUSES,
  STATUS_LABEL,
  STATUS_TONE,
  TYPE_LABEL,
  groupBy,
  groupName,
  isPriority,
  isStatus,
  matchesSearch,
  plural,
  previousAnswer,
} from "../components/requirements/logic";

// Statuses in which the backend accepts POST /review.
const EDITABLE = new Set(["ready_for_review", "changes_requested", "approved_locked"]);

type Bucket = "attention" | "clear" | "deferred";
type ChipKey = "all" | Bucket;

interface Draft {
  text: string;
  priority: RequirementPriority;
  status: RequirementStatus;
  answers: Record<number, string>; // question_index -> answer typed in this session
}

interface Derived {
  bucket: Bucket;
  attention: boolean;
  edited: boolean;
  group: string;
}

const label = (s: string) => s.replace(/_/g, " ");

function draftOf(req: Requirement): Draft {
  return { text: req.text, priority: req.priority, status: req.status, answers: {} };
}

function isEdited(req: Requirement, d: Draft): boolean {
  return (
    d.text.trim() !== req.text ||
    d.priority !== req.priority ||
    d.status !== req.status ||
    Object.values(d.answers).some((a) => a.trim() !== "")
  );
}

function hasUnansweredQuestion(req: Requirement, d: Draft): boolean {
  return req.clarifying_questions.some(
    (q, i) => (d.answers[i] ?? "").trim() === "" && previousAnswer(req.assumptions, q) === null,
  );
}

/**
 * Needs attention: status "needs_clarification", or ambiguities, or an unanswered question.
 * Deferred never counts. A "clear" item the freelancer accepted in bulk no longer counts.
 */
function needsAttention(req: Requirement, d: Draft, accepted: boolean): boolean {
  if (d.status === "deferred") return false;
  if (accepted && d.status === "clear") return false;
  return d.status === "needs_clarification" || req.ambiguities.length > 0 || hasUnansweredQuestion(req, d);
}

export default function FreelancerReview() {
  const { id = "" } = useParams();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [data, setData] = useState<ProjectRequirementsResponse | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<SendResponse | null>(null);

  // List controls
  const [chip, setChip] = useState<ChipKey>("attention");
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState<RequirementType | "">("");
  const [priorityFilter, setPriorityFilter] = useState<RequirementPriority | "">("");
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  const [expandedId, setExpandedId] = useState<string | null>(null);
  // Bulk "accepted" marks. Kept in this tab only: the API has no field for it.
  const [accepted, setAccepted] = useState<ReadonlySet<string>>(() => new Set());
  const [confirmBulk, setConfirmBulk] = useState(false);
  const initialised = useRef(false);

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
    load()
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not load the project."))
      .finally(() => setLoading(false));
  }, [load]);

  const editable = !!project && EDITABLE.has(project.status) && !sent;
  const reqs = useMemo(() => data?.requirements ?? [], [data]);

  const derived = useMemo(() => {
    const out: Record<string, Derived> = {};
    for (const r of reqs) {
      const d = drafts[r.id] ?? draftOf(r);
      const attention = needsAttention(r, d, accepted.has(r.id));
      out[r.id] = {
        attention,
        bucket: d.status === "deferred" ? "deferred" : attention ? "attention" : "clear",
        edited: isEdited(r, d),
        group: groupName(r.section_label, r.type),
      };
    }
    return out;
  }, [reqs, drafts, accepted]);

  const counts = useMemo(() => {
    const c = { all: reqs.length, attention: 0, clear: 0, deferred: 0 };
    for (const r of reqs) c[derived[r.id].bucket] += 1;
    return c;
  }, [reqs, derived]);

  // First load: open groups with attention items; default chip is "Needs attention" unless empty.
  useEffect(() => {
    if (initialised.current || reqs.length === 0) return;
    initialised.current = true;
    const open: Record<string, boolean> = {};
    for (const r of reqs) {
      const g = derived[r.id].group;
      open[g] = (open[g] ?? false) || derived[r.id].attention;
    }
    setOpenGroups(open);
    if (counts.attention === 0) setChip("all");
  }, [reqs, derived, counts.attention]);

  const editedIds = useMemo(() => reqs.filter((r) => derived[r.id].edited).map((r) => r.id), [reqs, derived]);
  const emptyTextIds = useMemo(
    () => reqs.filter((r) => (drafts[r.id]?.text ?? r.text).trim() === "").map((r) => r.id),
    [reqs, drafts],
  );

  // Warn before leaving the page with unsaved edits.
  useEffect(() => {
    if (editedIds.length === 0) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [editedIds.length]);

  const visible = useMemo(
    () =>
      reqs.filter((r) => {
        const d = drafts[r.id] ?? draftOf(r);
        // Keep the open row in view while it is being edited, even if it no longer matches the chip.
        if (chip !== "all" && derived[r.id].bucket !== chip && r.id !== expandedId) return false;
        if (typeFilter && r.type !== typeFilter) return false;
        if (priorityFilter && d.priority !== priorityFilter) return false;
        return matchesSearch(r.id, d.text, search);
      }),
    [reqs, drafts, derived, chip, typeFilter, priorityFilter, search, expandedId],
  );

  const groups = useMemo(() => groupBy(visible, (r) => derived[r.id].group), [visible, derived]);
  const allGroupNames = useMemo(() => Array.from(new Set(reqs.map((r) => derived[r.id].group))), [reqs, derived]);

  const bulkTargets = useMemo(
    () => visible.filter((r) => (drafts[r.id]?.status ?? r.status) === "clear" && !accepted.has(r.id)).map((r) => r.id),
    [visible, drafts, accepted],
  );

  const toggleRow = useCallback((reqId: string) => {
    setExpandedId((prev) => (prev === reqId ? null : reqId));
  }, []);

  const toggleGroup = useCallback((name: string) => {
    setOpenGroups((prev) => ({ ...prev, [name]: !prev[name] }));
  }, []);

  function setAllGroups(open: boolean) {
    setOpenGroups(Object.fromEntries(allGroupNames.map((g) => [g, open])));
  }

  function onSearchChange(value: string) {
    // Starting a search opens every group so matches are not hidden in collapsed ones.
    if (value.trim() && !search.trim()) setAllGroups(true);
    setSearch(value);
  }

  function clearFilters() {
    setChip("all");
    setSearch("");
    setTypeFilter("");
    setPriorityFilter("");
  }

  function update(reqId: string, patch: Partial<Draft>) {
    setDrafts((prev) => ({ ...prev, [reqId]: { ...prev[reqId], ...patch } }));
  }

  function setAnswer(req: Requirement, index: number, value: string) {
    const d = drafts[req.id];
    const answers = { ...d.answers, [index]: value };
    // Once every question has an answer, a "needs clarification" item becomes clear,
    // unless the freelancer already picked another status by hand.
    const allAnswered = req.clarifying_questions.every(
      (q, i) => (answers[i] ?? "").trim() !== "" || previousAnswer(req.assumptions, q) !== null,
    );
    let status = d.status;
    if (req.status === "needs_clarification" && d.status === req.status && allAnswered) status = "clear";
    if (req.status === "needs_clarification" && d.status === "clear" && !allAnswered) status = req.status;
    update(req.id, { answers, status });
  }

  function applyBulkAccept() {
    setAccepted((prev) => new Set([...prev, ...bulkTargets]));
    setConfirmBulk(false);
    setNotice(`${plural(bulkTargets.length, "requirement", "requirements")} marked as accepted.`);
  }

  /** Returns an error message, or null when every draft is valid. Opens the first bad row. */
  function validate(): string | null {
    const badChoice = reqs.find((r) => {
      const d = drafts[r.id];
      return d && (!isPriority(d.priority) || !isStatus(d.status));
    });
    const firstBad = emptyTextIds[0] ?? badChoice?.id;
    if (!firstBad) return null;
    setChip("all");
    setOpenGroups((prev) => ({ ...prev, [derived[firstBad].group]: true }));
    setExpandedId(firstBad);
    requestAnimationFrame(() =>
      document.getElementById(rowDomId(firstBad))?.scrollIntoView({ behavior: "smooth", block: "center" }),
    );
    if (emptyTextIds.length > 0) {
      return `${plural(emptyTextIds.length, "requirement has", "requirements have")} empty text. Add the text before saving.`;
    }
    return `${firstBad} has an invalid priority or status.`;
  }

  function buildReview(decision: FreelancerDecision): ReviewRequest {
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
    return { version: data?.version ?? 0, edits, answers, freelancer_decision: decision };
  }

  async function save() {
    if (!data) return;
    setError(null);
    setNotice(null);
    const invalid = validate();
    if (invalid) {
      setError(invalid);
      return;
    }
    setBusy(true);
    try {
      const res = await postReview(id, buildReview("revise"));
      await load();
      setNotice(`Draft saved (version ${res.version}).`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save your changes.");
    } finally {
      setBusy(false);
    }
  }

  async function saveAndSend() {
    if (!data || !project) return;
    setError(null);
    setNotice(null);
    const invalid = validate();
    if (invalid) {
      setError(invalid);
      return;
    }
    const open = reqs.filter((r) => (drafts[r.id]?.status ?? r.status) === "needs_clarification").length;
    if (
      open > 0 &&
      !window.confirm(
        `${plural(open, "requirement still needs", "requirements still need")} clarification. Their questions will be shown to the client. Send anyway?`,
      )
    ) {
      return;
    }
    setBusy(true);
    try {
      // The backend only sends from ready_for_review; a review saves the edits and moves
      // changes_requested / approved_locked projects back there.
      if (editedIds.length > 0 || project.status !== "ready_for_review") {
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

  const clientLink = sent
    ? /^https?:\/\//.test(sent.client_url)
      ? sent.client_url
      : `${window.location.origin}${sent.client_url}`
    : null;

  const chipOptions: CountChipOption<ChipKey>[] = [
    { key: "all", label: "All", count: counts.all },
    { key: "attention", label: "Needs attention", count: counts.attention },
    { key: "clear", label: "Clear", count: counts.clear },
    { key: "deferred", label: "Deferred", count: counts.deferred },
  ];

  return (
    <main className="review-page review-page--compact">
      <p className="muted back-link">
        <Link to={`/projects/${id}`}>← Project overview</Link>
      </p>

      <StickyHeader
        title="Review requirements"
        meta={
          <>
            {project?.name ?? "…"}
            {data && project && ` · Version ${data.version} · ${label(project.status)}`}
          </>
        }
        actions={
          data && editable ? (
            <>
              <span className={editedIds.length ? "unsaved unsaved--on" : "unsaved"} role="status">
                {editedIds.length ? `Unsaved changes (${editedIds.length})` : "All changes saved"}
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                disabled={busy || editedIds.length === 0}
                onClick={save}
              >
                Save draft
              </button>
              <button type="button" className="btn btn-primary btn-small" disabled={busy} onClick={saveAndSend}>
                {busy ? "Working…" : "Send to client"}
              </button>
            </>
          ) : undefined
        }
      >
        {data && (
          <>
            <ClampedText id="freelancer-summary" text={data.summary} lines={2} className="sticky-header__summary" />
            <CountChips options={chipOptions} selected={chip} onSelect={setChip} ariaLabel="Filter by state" />
          </>
        )}
      </StickyHeader>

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
      {clientLink && sent && (
        <div role="status" className="alert alert-success">
          Sent to the client as version {sent.version}. Share this link with them:
          <div className="link-row">
            <code>{clientLink}</code>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => void navigator.clipboard?.writeText(clientLink)}
            >
              Copy
            </button>
          </div>
        </div>
      )}
      {loading && <p className="muted list-message">Loading requirements…</p>}
      {project && (project.status === "processing" || project.status === "failed") && (
        <div className="alert alert-warning">
          Requirements are not ready yet (status: {label(project.status)}).{" "}
          <Link to={`/projects/${id}`}>Back to the project</Link>
        </div>
      )}
      {project && !editable && !sent && data && (
        <div className="alert alert-warning">This version is {label(project.status)} and can no longer be edited.</div>
      )}

      {data && (
        <section className="list-panel" aria-label="Requirements">
          <div className="list-tools">
            <label className="visually-hidden" htmlFor="req-search">
              Search requirements
            </label>
            <input
              id="req-search"
              className="select-input list-tools__search"
              type="search"
              placeholder="Search by ID or text"
              value={search}
              onChange={(e) => onSearchChange(e.target.value)}
            />
            <label className="visually-hidden" htmlFor="req-type">
              Type
            </label>
            <select
              id="req-type"
              className="select-input list-tools__select"
              value={typeFilter}
              onChange={(e) => {
                const v = e.target.value;
                setTypeFilter(v === "functional" || v === "non_functional" ? v : "");
              }}
            >
              <option value="">All types</option>
              <option value="functional">{TYPE_LABEL.functional}</option>
              <option value="non_functional">{TYPE_LABEL.non_functional}</option>
            </select>
            <label className="visually-hidden" htmlFor="req-priority">
              Priority
            </label>
            <select
              id="req-priority"
              className="select-input list-tools__select"
              value={priorityFilter}
              onChange={(e) => {
                const v = e.target.value;
                setPriorityFilter(isPriority(v) ? v : "");
              }}
            >
              <option value="">All priorities</option>
              {PRIORITIES.map((p) => (
                <option key={p} value={p}>
                  {PRIORITY_LABEL[p]}
                </option>
              ))}
            </select>
          </div>

          <div className="list-actions">
            <button type="button" className="link-button" onClick={() => setAllGroups(true)}>
              Expand all
            </button>
            <button type="button" className="link-button" onClick={() => setAllGroups(false)}>
              Collapse all
            </button>
            {editable && (
              <button
                type="button"
                className="link-button list-actions__bulk"
                disabled={bulkTargets.length === 0}
                onClick={() => setConfirmBulk(true)}
              >
                Mark all clear items as accepted ({bulkTargets.length})
              </button>
            )}
          </div>

          {confirmBulk && (
            <div className="confirm-box" role="alertdialog" aria-labelledby="bulk-confirm-text">
              <p id="bulk-confirm-text">
                Mark {plural(bulkTargets.length, "visible clear requirement", "visible clear requirements")} as
                accepted? They will no longer count as needing attention. This is kept in this tab only and is not
                saved to the server.
              </p>
              <div className="confirm-box__actions">
                <button type="button" className="btn btn-primary btn-small" onClick={applyBulkAccept}>
                  Mark as accepted
                </button>
                <button type="button" className="btn btn-secondary btn-small" onClick={() => setConfirmBulk(false)}>
                  Cancel
                </button>
              </div>
            </div>
          )}

          {reqs.length === 0 && <p className="list-message">No requirements were extracted from this document.</p>}
          {reqs.length > 0 && visible.length === 0 && (
            <div className="list-message">
              <p>No requirements match.</p>
              <button type="button" className="btn btn-secondary btn-small" onClick={clearFilters}>
                Clear filters
              </button>
            </div>
          )}

          {groups.map((g) => (
            <RequirementGroup
              key={g.name}
              name={g.name}
              total={g.items.length}
              attention={g.items.filter((r) => derived[r.id].attention).length}
              expanded={openGroups[g.name] ?? false}
              onToggle={toggleGroup}
            >
              {g.items.map((r) => {
                const d = drafts[r.id] ?? draftOf(r);
                const expanded = expandedId === r.id;
                return (
                  <RequirementRow
                    key={r.id}
                    id={r.id}
                    text={d.text}
                    sourceQuote={r.source_quote}
                    statusLabel={STATUS_LABEL[d.status]}
                    statusTone={STATUS_TONE[d.status]}
                    priority={d.priority}
                    warning={r.ambiguities.length > 0 ? "Has ambiguities" : undefined}
                    edited={derived[r.id].edited}
                    note={accepted.has(r.id) && d.status === "clear" ? "Accepted" : undefined}
                    expanded={expanded}
                    onToggle={toggleRow}
                  >
                    {expanded ? (
                      <RequirementDetails
                        req={r}
                        draft={d}
                        disabled={!editable || busy}
                        onUpdate={(patch) => update(r.id, patch)}
                        onAnswer={(i, v) => setAnswer(r, i, v)}
                      />
                    ) : undefined}
                  </RequirementRow>
                );
              })}
            </RequirementGroup>
          ))}
        </section>
      )}
    </main>
  );
}

interface DetailsProps {
  req: Requirement;
  draft: Draft;
  disabled: boolean;
  onUpdate: (patch: Partial<Draft>) => void;
  onAnswer: (index: number, value: string) => void;
}

/** The expanded, editable body of one requirement row. */
function RequirementDetails({ req, draft, disabled, onUpdate, onAnswer }: DetailsProps) {
  const textId = `text-${req.id}`;
  const textEmpty = draft.text.trim() === "";
  const ownAssumptions = req.assumptions.filter(
    (a) => !req.clarifying_questions.some((q) => a.startsWith(`${q} -> `)),
  );
  return (
    <div className="req-details">
      <div className="req-details__field">
        <label className="field-label" htmlFor={textId}>
          Requirement text
        </label>
        <textarea
          id={textId}
          className="text-area"
          rows={3}
          value={draft.text}
          disabled={disabled}
          aria-invalid={textEmpty || undefined}
          aria-describedby={textEmpty ? `${textId}-error` : undefined}
          onChange={(e) => onUpdate({ text: e.target.value })}
        />
        {textEmpty && (
          <p className="field-error" id={`${textId}-error`}>
            Requirement text cannot be empty.
          </p>
        )}
      </div>

      <SourceQuote quote={req.source_quote} label={`From the document (${req.chunk_id})`} />

      {req.ambiguities.length > 0 && (
        <div className="req-details__block">
          <h4 className="req-details__heading">Ambiguities</h4>
          <ul className="plain-list">
            {req.ambiguities.map((a, i) => (
              <li key={i}>{a}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="req-details__block">
        <h4 className="req-details__heading">Clarifying questions</h4>
        {req.clarifying_questions.length === 0 ? (
          <p className="muted">No clarifying questions.</p>
        ) : (
          <div className="qa-stack">
            {req.clarifying_questions.map((q, i) => {
              const prev = previousAnswer(req.assumptions, q);
              return (
                <AnswerField
                  key={i}
                  id={`answer-${req.id}-${i}`}
                  question={q}
                  previous={prev}
                  value={draft.answers[i] ?? ""}
                  placeholder={prev ? "Change the answer…" : "Answer it yourself, or leave it for the client"}
                  disabled={disabled}
                  onChange={(v) => onAnswer(i, v)}
                />
              );
            })}
          </div>
        )}
      </div>

      {ownAssumptions.length > 0 && (
        <div className="req-details__block">
          <h4 className="req-details__heading">Assumptions</h4>
          <ul className="plain-list">
            {ownAssumptions.map((a, i) => (
              <li key={i}>{a}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="req-controls">
        <label>
          <span className="field-label">Priority</span>
          <select
            className="select-input"
            value={draft.priority}
            disabled={disabled}
            onChange={(e) => {
              const v = e.target.value;
              if (isPriority(v)) onUpdate({ priority: v });
            }}
          >
            {PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {PRIORITY_LABEL[p]}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span className="field-label">Status</span>
          <select
            className="select-input"
            value={draft.status}
            disabled={disabled}
            onChange={(e) => {
              const v = e.target.value;
              if (isStatus(v)) onUpdate({ status: v });
            }}
          >
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {STATUS_LABEL[s]}
              </option>
            ))}
          </select>
        </label>
      </div>
      <p className="muted req-details__meta">
        {TYPE_LABEL[req.type]} · verify by {label(req.verification_method)}
        {req.source_ref ? ` · document ID ${req.source_ref}` : ""}
      </p>
    </div>
  );
}
