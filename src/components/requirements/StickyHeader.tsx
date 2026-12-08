import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

export interface StickyHeaderProps {
  title: ReactNode;
  /** Small line under the title, e.g. version and author. */
  meta?: ReactNode;
  /** Right-hand side: status chip or the primary action. */
  actions?: ReactNode;
  /** Extra rows inside the sticky area (summary, count chips). */
  children?: ReactNode;
}

/** Compact header that stays at the top of the viewport while the list scrolls. */
export function StickyHeader({ title, meta, actions, children }: StickyHeaderProps) {
  return (
    <header className="sticky-header">
      <div className="sticky-header__top">
        <div className="sticky-header__titles">
          <h1 className="sticky-header__title">{title}</h1>
          {meta && <div className="sticky-header__meta">{meta}</div>}
        </div>
        {actions && <div className="sticky-header__actions">{actions}</div>}
      </div>
      {children}
    </header>
  );
}

export interface ClampedTextProps {
  text: string;
  /** Lines shown while collapsed. */
  lines: number;
  id: string;
  className?: string;
}

/** Plain text limited to N lines with a "Show more" toggle (shown only when it overflows). */
export function ClampedText({ text, lines, id, className }: ClampedTextProps) {
  const ref = useRef<HTMLParagraphElement>(null);
  const [open, setOpen] = useState(false);
  const [overflows, setOverflows] = useState(false);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || open) return;
    const measure = () => setOverflows(el.scrollHeight > el.clientHeight + 1);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [text, lines, open]);

  return (
    <div className={className}>
      <p
        ref={ref}
        id={id}
        className={open ? "clamped-text" : "clamped-text clamped-text--closed"}
        style={open ? undefined : { WebkitLineClamp: lines }}
      >
        {text}
      </p>
      {(overflows || open) && (
        <button
          type="button"
          className="link-button"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen((v) => !v)}
        >
          {open ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}

export default StickyHeader;
