import { memo, type ReactNode } from "react";
import type { RequirementPriority } from "../../types/api";
import { PRIORITY_LABEL, type Tone } from "./logic";

export function Chip({ label, tone = "neutral" }: { label: string; tone?: Tone }) {
  return <span className={`status-chip status-chip--${tone}`}>{label}</span>;
}

/** A verbatim quote from the client's document, rendered as plain text. */
export function SourceQuote({ quote, label = "From the document" }: { quote: string; label?: string }) {
  return (
    <figure className="source-quote">
      <figcaption className="source-quote__label">{label}</figcaption>
      <blockquote className="source-quote__text">{quote}</blockquote>
    </figure>
  );
}

export const rowDomId = (reqId: string): string => `req-${reqId.replace(/[^A-Za-z0-9_-]/g, "_")}`;

export interface RequirementRowProps {
  id: string;
  text: string;
  sourceQuote: string;
  statusLabel: string;
  statusTone: Tone;
  priority?: RequirementPriority;
  /** Accessible text for the warning icon, e.g. "Has ambiguities". No icon when empty. */
  warning?: string;
  /** Shows a "Changed" chip (changed since the previous version). */
  changed?: boolean;
  /** Shows an "Edited" chip (unsaved local edits). */
  edited?: boolean;
  /** Optional extra chip, e.g. "Accepted". */
  note?: string;
  expanded: boolean;
  onToggle: (id: string) => void;
  /**
   * Body shown when expanded. Pass it only for the expanded row so the other rows stay
   * cheap. When omitted, a read-only body (full text and source quote) is shown.
   */
  children?: ReactNode;
}

function RequirementRowImpl({
  id,
  text,
  sourceQuote,
  statusLabel,
  statusTone,
  priority,
  warning,
  changed,
  edited,
  note,
  expanded,
  onToggle,
  children,
}: RequirementRowProps) {
  const domId = rowDomId(id);
  const classes = ["req-row"];
  if (expanded) classes.push("req-row--open");
  if (changed) classes.push("req-row--changed");
  return (
    <li className={classes.join(" ")} id={domId} data-req-id={id}>
      <button
        type="button"
        className="req-row__head"
        id={`${domId}-head`}
        aria-expanded={expanded}
        aria-controls={`${domId}-body`}
        onClick={() => onToggle(id)}
      >
        <span className="req-row__chevron" aria-hidden="true">
          {expanded ? "▾" : "▸"}
        </span>
        <span className="req-row__id">{id}</span>
        <span className="req-row__text">{text || "(no text)"}</span>
        <span className="req-row__meta">
          {warning && (
            <span className="req-row__warn" role="img" aria-label={warning} title={warning}>
              ⚠
            </span>
          )}
          {changed && <Chip label="Changed" tone="info" />}
          {edited && <Chip label="Edited" tone="info" />}
          {note && <Chip label={note} tone="neutral" />}
          {priority && <span className="priority-badge">{PRIORITY_LABEL[priority]}</span>}
          <Chip label={statusLabel} tone={statusTone} />
        </span>
      </button>
      {expanded && (
        <div className="req-row__body" id={`${domId}-body`} role="region" aria-labelledby={`${domId}-head`}>
          {children ?? (
            <>
              <p className="req-row__full">{text}</p>
              <SourceQuote quote={sourceQuote} />
            </>
          )}
        </div>
      )}
    </li>
  );
}

/** One compact line per requirement; click, Enter or Space expands it in place. */
export const RequirementRow = memo(RequirementRowImpl);
export default RequirementRow;
