import type { ReactNode } from "react";
import { plural } from "./logic";

export interface RequirementGroupProps {
  name: string;
  total: number;
  /** Items in this group that need attention; omit to hide the attention count. */
  attention?: number;
  /** Wording for the attention count, e.g. "need attention" or "need your answer". */
  attentionLabel?: string;
  expanded: boolean;
  onToggle: (name: string) => void;
  /** Rows (RequirementRow elements). Rendered only while expanded. */
  children: ReactNode;
}

export function RequirementGroup({
  name,
  total,
  attention,
  attentionLabel = "need attention",
  expanded,
  onToggle,
  children,
}: RequirementGroupProps) {
  const bodyId = `group-${name.replace(/[^A-Za-z0-9_-]/g, "_")}`;
  return (
    <section className="req-group">
      <h3 className="req-group__title">
        <button
          type="button"
          className="req-group__head"
          aria-expanded={expanded}
          aria-controls={bodyId}
          onClick={() => onToggle(name)}
        >
          <span className="req-row__chevron" aria-hidden="true">
            {expanded ? "▾" : "▸"}
          </span>
          <span className="req-group__name">
            {name} ({total})
          </span>
          {attention !== undefined && attention > 0 && (
            <span className="req-group__attention">
              {" · "}
              {plural(attention, attentionLabel.replace(/^need /, "needs "), attentionLabel)}
            </span>
          )}
        </button>
      </h3>
      {expanded && (
        <ul className="req-list" id={bodyId}>
          {children}
        </ul>
      )}
    </section>
  );
}

export default RequirementGroup;
