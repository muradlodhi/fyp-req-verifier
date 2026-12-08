import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { ApiError, getClientReview, postClientDecision } from "../api/client";
import type {
  ApprovalRecord,
  ClientDecisionAnswer,
  ClientQuestion,
  ClientRequirement,
  ClientReviewResponse,
  ProjectStatus,
} from "../types/api";
import { AnswerField } from "../components/requirements/AnswerField";
import { RequirementGroup } from "../components/requirements/RequirementGroup";
import { Chip, RequirementRow, SourceQuote } from "../components/requirements/RequirementRow";
import { ClampedText, StickyHeader } from "../components/requirements/StickyHeader";
import {
  answerKey,
  groupBy,
  groupName,
  isValidEmail,
  plural,
  previousAnswer,
  type Tone,
} from "../components/requirements/logic";

// NOTE: the token is only ever passed to the API layer. Never log it or send it anywhere else.

type LoadState =
  | { kind: "loading" }
  | { kind: "invalid" }
  | { kind: "error"; message: string }
  | { kind: "ready"; data: ClientReviewResponse };

type Mode = "idle" | "confirm" | "changes";

type Result = { kind: "approved"; record?: ApprovalRecord } | { kind: "changes" };

interface AnswerState {
  answer: string;
  open: boolean;
}

interface PendingItem {
  req: ClientRequirement;
  questions: ClientQuestion[];
}

const STATUS_CHIP: Partial<Record<ProjectStatus, { label: string; tone: Tone }>> = {
  sent_to_client: { label: "Awaiting your approval", tone: "warn" },
  approved_locked: { label: "Approved and locked", tone: "ok" },
  changes_requested: { label: "Changes requested", tone: "info" },
  superseded: { label: "Replaced by a newer version", tone: "muted" },
};

const NETWORK_MESSAGE = "We couldn't reach the server. Check your internet connection and try again.";

function scrollToField(id: string) {
  const el = document.getElementById(id);
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.focus({ preventScroll: true });
}

function formatDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export default function ClientReview() {
  const { token = "" } = useParams();
  const [load, setLoad] = useState<LoadState>({ kind: "loading" });
  const [answers, setAnswers] = useState<Record<string, AnswerState>>({});
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [comment, setComment] = useState("");
  const [mode, setMode] = useState<Mode>("idle");
  const [approveAttempted, setApproveAttempted] = useState(false);
  const [changesAttempted, setChangesAttempted] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [viewAll, setViewAll] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  const confirmRef = useRef<HTMLButtonElement>(null);
  const requestSeq = useRef(0);

  const fetchReview = useCallback(async () => {
    // Only the latest request may update the page (guards against out-of-order responses).
    const seq = ++requestSeq.current;
    setLoad({ kind: "loading" });
    try {
      const data = await getClientReview(token);
      if (seq === requestSeq.current) setLoad({ kind: "ready", data });
    } catch (err) {
      if (seq !== requestSeq.current) return;
      if (err instanceof ApiError && (err.code === "invalid_token" || err.code === "not_found")) {
        setLoad({ kind: "invalid" });
      } else {
        setLoad({ kind: "error", message: NETWORK_MESSAGE });
      }
    }
  }, [token]);

  useEffect(() => {
    void fetchReview();
  }, [fetchReview]);

  useEffect(() => {
    if (mode === "confirm") confirmRef.current?.focus();
  }, [mode]);

  const data = load.kind === "ready" ? load.data : null;

  // Questions that still need the client's answer, fixed at load time so blocks
  // do not disappear while the client is typing.
  const pending = useMemo<PendingItem[]>(() => {
    if (!data) return [];
    const byReq = new Map(data.requirements.map((r) => [r.id, r]));
    const items = new Map<string, PendingItem>();
    for (const q of data.questions) {
      const req = byReq.get(q.req_id);
      if (!req || previousAnswer(req.assumptions, q.question) !== null) continue;
      const item = items.get(req.id);
      if (item) item.questions.push(q);
      else items.set(req.id, { req, questions: [q] });
    }
    // Keep the document order.
    return data.requirements.flatMap((r) => {
      const item = items.get(r.id);
      return item ? [item] : [];
    });
  }, [data]);

  const pendingIds = useMemo(() => new Set(pending.map((p) => p.req.id)), [pending]);
  const pendingQuestions = useMemo(() => pending.flatMap((p) => p.questions), [pending]);

  const changedIds = useMemo(
    () => new Set(data && data.version > 1 ? data.changed_req_ids : []),
    [data],
  );

  const groups = useMemo(
    () => (data ? groupBy(data.requirements, (r) => groupName(r.section_label, r.type)) : []),
    [data],
  );

  // ---- Validation (errors show only after the first attempt) ----
  const questionErrors = useMemo(() => {
    const out: Record<string, string> = {};
    for (const q of pendingQuestions) {
      const key = answerKey(q.req_id, q.question_index);
      const a = answers[key];
      if (!a || (a.answer.trim() === "" && !a.open)) out[key] = "Answer this question or accept it as open.";
    }
    return out;
  }, [pendingQuestions, answers]);

  const nameError = name.trim() === "" ? "Enter your name." : null;
  const emailError =
    email.trim() === ""
      ? "Enter your e-mail address."
      : isValidEmail(email)
        ? null
        : "Enter a valid e-mail address, for example name@example.com.";
  const commentError = comment.trim() === "" ? "Describe what should change." : null;

  const showApproveErrors = approveAttempted && mode !== "changes";
  const showChangesErrors = changesAttempted && mode === "changes";
  const showPersonErrors = showApproveErrors || showChangesErrors;
  const openQuestionCount = Object.keys(questionErrors).length;

  function setAnswer(key: string, patch: Partial<AnswerState>) {
    setAnswers((prev) => {
      const current: AnswerState = prev[key] ?? { answer: "", open: false };
      return { ...prev, [key]: { ...current, ...patch } };
    });
  }

  function buildAnswers(onlyFilled: boolean): ClientDecisionAnswer[] {
    return pendingQuestions
      .map((q) => {
        const a = answers[answerKey(q.req_id, q.question_index)];
        return {
          req_id: q.req_id,
          question_index: q.question_index,
          answer: a?.answer.trim() ?? "",
          accepted_as_open: a?.open ?? false,
        };
      })
      .filter((a) => !onlyFilled || a.answer !== "" || a.accepted_as_open);
  }

  function onApproveClick() {
    setApproveAttempted(true);
    setSubmitError(null);
    const firstQuestion = pendingQuestions.find((q) => questionErrors[answerKey(q.req_id, q.question_index)]);
    if (firstQuestion) return scrollToField(`answer-${firstQuestion.req_id}-${firstQuestion.question_index}`);
    if (nameError) return scrollToField("approver-name");
    if (emailError) return scrollToField("approver-email");
    setMode("confirm");
  }

  function onRequestChangesClick() {
    setSubmitError(null);
    setMode("changes");
    requestAnimationFrame(() => scrollToField("change-comment"));
  }

  function cancelMode() {
    setMode("idle");
    setChangesAttempted(false);
    setSubmitError(null);
  }

  async function submit(decision: "approve" | "changes_requested") {
    if (!data) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await postClientDecision(token, {
        decision,
        comment: decision === "changes_requested" ? comment.trim() : undefined,
        answers: buildAnswers(decision === "changes_requested"),
        approver_name: name.trim(),
        approver_email: email.trim(),
      });
      setResult(
        decision === "approve" ? { kind: "approved", record: res.approval_record } : { kind: "changes" },
      );
      setMode("idle");
      window.scrollTo({ top: 0 });
    } catch (err) {
      if (err instanceof ApiError && err.code === "invalid_token") {
        setLoad({ kind: "invalid" });
      } else if (err instanceof ApiError && err.code === "wrong_status") {
        // Someone already decided on this version: reload to show its current state.
        setMode("idle");
        setNotice("A decision was already recorded for this version.");
        await fetchReview();
      } else if (err instanceof ApiError && err.code === "invalid_input") {
        setSubmitError(err.message);
      } else {
        setSubmitError(NETWORK_MESSAGE);
      }
    } finally {
      setSubmitting(false);
    }
  }

  function onSendChanges() {
    setChangesAttempted(true);
    if (commentError) return scrollToField("change-comment");
    if (nameError) return scrollToField("approver-name");
    if (emailError) return scrollToField("approver-email");
    void submit("changes_requested");
  }

  const toggleRow = useCallback((id: string) => setExpandedId((prev) => (prev === id ? null : id)), []);
  const toggleGroup = useCallback(
    (g: string) => setOpenGroups((prev) => ({ ...prev, [g]: !(prev[g] ?? true) })),
    [],
  );

  // ---- Non-ready states ----
  if (load.kind === "loading") {
    return (
      <main className="client-page" aria-busy="true" aria-label="Loading the review">
        <div className="skeleton skeleton--title" />
        <div className="skeleton skeleton--line" />
        <div className="skeleton skeleton--line skeleton--short" />
        <div className="skeleton skeleton--block" />
        <div className="skeleton skeleton--block" />
        <span className="visually-hidden">Loading…</span>
      </main>
    );
  }
  if (load.kind === "invalid") {
    return (
      <main className="client-page">
        <section className="card state-card">
          <h1 className="page-title">This link can't be opened</h1>
          <p>The link may be mistyped or may have expired. Ask the person who sent it to you for a new link.</p>
        </section>
      </main>
    );
  }
  if (load.kind === "error") {
    return (
      <main className="client-page">
        <section className="card state-card" role="alert">
          <h1 className="page-title">We couldn't load this review</h1>
          <p>{load.message}</p>
          <button type="button" className="btn btn-primary" onClick={() => void fetchReview()}>
            Retry
          </button>
        </section>
      </main>
    );
  }

  const review = load.data;
  const effectiveStatus: ProjectStatus =
    result?.kind === "approved" ? "approved_locked" : result?.kind === "changes" ? "changes_requested" : review.status;
  const statusChip = STATUS_CHIP[effectiveStatus] ?? { label: "Not available", tone: "muted" as Tone };
  const formOpen = !result && review.status === "sent_to_client";

  const barMessage = (() => {
    if (!showApproveErrors) return null;
    const parts: string[] = [];
    if (openQuestionCount > 0) {
      parts.push(`${plural(openQuestionCount, "question still needs", "questions still need")} an answer.`);
    }
    if (nameError || emailError) parts.push("Add your name and a valid e-mail.");
    return parts.length === 0 ? null : parts.join(" ");
  })();

  return (
    <main className={formOpen ? "client-page client-page--with-bar" : "client-page"}>
      <StickyHeader
        title={review.project_name}
        meta={`Version ${review.version} · Prepared by ${review.prepared_by}`}
        actions={<Chip label={statusChip.label} tone={statusChip.tone} />}
      />

      {notice && (
        <div role="status" className="alert alert-warning">
          {notice}
        </div>
      )}

      {result?.kind === "approved" && (
        <section className="card result-card" role="status">
          <h2 className="section-title">Version {review.version} approved and locked</h2>
          <p>Thank you. This version is now the agreed list of requirements.</p>
          {result.record ? (
            <dl className="record-list">
              <dt>Version</dt>
              <dd>{result.record.version}</dd>
              <dt>Requirements hash</dt>
              <dd className="mono">{result.record.requirements_hash}</dd>
              <dt>Approved at</dt>
              <dd>{formatDate(result.record.approved_at)}</dd>
              <dt>Approver e-mail</dt>
              <dd>{result.record.approver_email}</dd>
            </dl>
          ) : (
            <p className="muted">The approval was recorded, but no approval record was returned.</p>
          )}
        </section>
      )}
      {result?.kind === "changes" && (
        <section className="card result-card" role="status">
          <h2 className="section-title">Sent to the freelancer</h2>
          <p>Your change request was sent. You will get a link to a new version to review.</p>
        </section>
      )}
      {!result && review.status === "approved_locked" && (
        <section className="card result-card" role="status">
          <h2 className="section-title">Version {review.version} is approved and locked</h2>
          <p>This version was already approved. No further action is needed.</p>
        </section>
      )}
      {!result && review.status === "changes_requested" && (
        <section className="card result-card" role="status">
          <h2 className="section-title">Changes requested</h2>
          <p>Changes were already requested for this version. The freelancer will send you a new version.</p>
        </section>
      )}
      {!result && review.status === "superseded" && (
        <section className="card result-card" role="status">
          <h2 className="section-title">This version was replaced</h2>
          <p>A newer version exists. Ask the freelancer for the latest link.</p>
        </section>
      )}

      {formOpen && (
        <>
          <section className="client-section" aria-labelledby="summary-title">
            <h2 className="section-title" id="summary-title">
              Summary
            </h2>
            <ClampedText id="client-summary" text={review.summary} lines={4} />
          </section>

          {changedIds.size > 0 && (
            <p className="changed-note" role="note">
              <span aria-hidden="true">
                <Chip label="Changed" tone="info" />
              </span>{" "}
              {plural(changedIds.size, "requirement", "requirements")} changed since version {review.version - 1}.
            </p>
          )}

          <section className="client-section" aria-labelledby="pending-title">
            <h2 className="section-title" id="pending-title">
              Needs your answer ({pending.length})
            </h2>
            {pending.length === 0 ? (
              <p className="muted">Nothing needs your answer.</p>
            ) : (
              <div className="pending-list">
                {pending.map(({ req, questions }) => (
                  <article key={req.id} className="pending-item" aria-labelledby={`pending-${req.id}`}>
                    <div className="pending-item__head" id={`pending-${req.id}`}>
                      <span className="req-row__id">{req.id}</span>
                      {changedIds.has(req.id) && <Chip label="Changed" tone="info" />}
                    </div>
                    <p className="pending-item__text">{req.text}</p>
                    <SourceQuote quote={req.source_quote} label="From your document" />
                    {questions.map((q) => {
                      const key = answerKey(q.req_id, q.question_index);
                      const a = answers[key];
                      return (
                        <AnswerField
                          key={key}
                          id={`answer-${q.req_id}-${q.question_index}`}
                          question={q.question}
                          value={a?.answer ?? ""}
                          placeholder="Your answer"
                          disabled={submitting}
                          error={showApproveErrors ? questionErrors[key] : null}
                          onChange={(v) => setAnswer(key, { answer: v })}
                          acceptOpen={{
                            checked: a?.open ?? false,
                            onChange: (checked) => setAnswer(key, { open: checked }),
                          }}
                        />
                      );
                    })}
                  </article>
                ))}
              </div>
            )}
          </section>

          <section className="client-section" aria-labelledby="assumptions-title">
            <h2 className="section-title" id="assumptions-title">
              Assumptions
            </h2>
            {review.assumptions.length === 0 ? (
              <p className="muted">No general assumptions.</p>
            ) : (
              <ul className="plain-list">
                {review.assumptions.map((a, i) => (
                  <li key={i}>{a}</li>
                ))}
              </ul>
            )}
          </section>

          <section className="client-section" aria-label="All requirements">
            <button
              type="button"
              className="view-all-toggle"
              aria-expanded={viewAll}
              aria-controls="all-requirements"
              onClick={() => setViewAll((v) => !v)}
            >
              <span className="req-row__chevron" aria-hidden="true">
                {viewAll ? "▾" : "▸"}
              </span>
              View all requirements ({review.requirements.length})
            </button>
            {viewAll && (
              <div id="all-requirements" className="list-panel">
                {groups.map((g) => (
                  <RequirementGroup
                    key={g.name}
                    name={g.name}
                    total={g.items.length}
                    attention={g.items.filter((r) => pendingIds.has(r.id)).length}
                    attentionLabel="need your answer"
                    expanded={openGroups[g.name] ?? true}
                    onToggle={toggleGroup}
                  >
                    {g.items.map((r) => {
                      const isPending = pendingIds.has(r.id);
                      return (
                        <RequirementRow
                          key={r.id}
                          id={r.id}
                          text={r.text}
                          sourceQuote={r.source_quote}
                          statusLabel={
                            isPending ? "Needs your answer" : r.clarifying_questions.length ? "Answered" : "No questions"
                          }
                          statusTone={isPending ? "warn" : r.clarifying_questions.length ? "ok" : "neutral"}
                          changed={changedIds.has(r.id)}
                          expanded={expandedId === r.id}
                          onToggle={toggleRow}
                        />
                      );
                    })}
                  </RequirementGroup>
                ))}
              </div>
            )}
          </section>

          {mode === "changes" && (
            <section className="client-section card" aria-labelledby="changes-title">
              <h2 className="section-title" id="changes-title">
                Request changes
              </h2>
              <label className="field-label" htmlFor="change-comment">
                What should change?
              </label>
              <textarea
                id="change-comment"
                className="text-area"
                rows={4}
                value={comment}
                disabled={submitting}
                aria-invalid={showChangesErrors && commentError ? true : undefined}
                aria-describedby={showChangesErrors && commentError ? "change-comment-error" : undefined}
                onChange={(e) => setComment(e.target.value)}
              />
              {showChangesErrors && commentError && (
                <p className="field-error" id="change-comment-error">
                  {commentError}
                </p>
              )}
            </section>
          )}

          <section className="client-section" aria-labelledby="approver-title">
            <h2 className="section-title" id="approver-title">
              Your details
            </h2>
            <div className="approver-grid">
              <div className="field">
                <label className="field-label" htmlFor="approver-name">
                  Name
                </label>
                <input
                  id="approver-name"
                  className="select-input"
                  type="text"
                  autoComplete="name"
                  value={name}
                  disabled={submitting}
                  aria-invalid={showPersonErrors && nameError ? true : undefined}
                  aria-describedby={showPersonErrors && nameError ? "approver-name-error" : undefined}
                  onChange={(e) => setName(e.target.value)}
                />
                {showPersonErrors && nameError && (
                  <p className="field-error" id="approver-name-error">
                    {nameError}
                  </p>
                )}
              </div>
              <div className="field">
                <label className="field-label" htmlFor="approver-email">
                  E-mail
                </label>
                <input
                  id="approver-email"
                  className="select-input"
                  type="email"
                  autoComplete="email"
                  value={email}
                  disabled={submitting}
                  aria-invalid={showPersonErrors && emailError ? true : undefined}
                  aria-describedby={showPersonErrors && emailError ? "approver-email-error" : undefined}
                  onChange={(e) => setEmail(e.target.value)}
                />
                {showPersonErrors && emailError && (
                  <p className="field-error" id="approver-email-error">
                    {emailError}
                  </p>
                )}
              </div>
            </div>
          </section>

          <div className="review-bar client-bar">
            {mode === "confirm" ? (
              <>
                <p className="client-bar__message" id="confirm-text">
                  Approving locks version {review.version}. Later changes need a new version that you approve again.
                </p>
                <div className="review-bar-actions">
                  <button type="button" className="btn btn-secondary" disabled={submitting} onClick={cancelMode}>
                    Cancel
                  </button>
                  <button
                    ref={confirmRef}
                    type="button"
                    className="btn btn-primary"
                    aria-describedby="confirm-text"
                    disabled={submitting}
                    onClick={() => void submit("approve")}
                  >
                    {submitting ? "Approving…" : "Confirm approval"}
                  </button>
                </div>
              </>
            ) : mode === "changes" ? (
              <>
                <p className="client-bar__message">Describe the changes above, then send them to the freelancer.</p>
                <div className="review-bar-actions">
                  <button type="button" className="btn btn-secondary" disabled={submitting} onClick={cancelMode}>
                    Cancel
                  </button>
                  <button type="button" className="btn btn-primary" disabled={submitting} onClick={onSendChanges}>
                    {submitting ? "Sending…" : "Send change request"}
                  </button>
                </div>
              </>
            ) : (
              <>
                <p className={barMessage ? "client-bar__message client-bar__message--error" : "client-bar__message"} role="status">
                  {barMessage ??
                    (pending.length > 0
                      ? `${plural(pendingQuestions.length, "question", "questions")} to answer before approving`
                      : "Check the list, then approve it")}
                </p>
                <div className="review-bar-actions">
                  <button type="button" className="btn btn-secondary" onClick={onRequestChangesClick}>
                    Request changes
                  </button>
                  <button type="button" className="btn btn-primary" onClick={onApproveClick}>
                    Approve and lock v{review.version}
                  </button>
                </div>
              </>
            )}
            {submitError && (
              <p className="field-error client-bar__error" role="alert">
                {submitError}
              </p>
            )}
          </div>
        </>
      )}
    </main>
  );
}
