import type { ReactNode } from "react";
import type { FriendlyError } from "../lib/errors";

interface ErrorPanelProps {
  error: FriendlyError;
  /** Shown as a button when the error is retryable. */
  onRetry?: () => void;
  retryLabel?: string;
  busy?: boolean;
  /** Extra buttons or links next to Retry. */
  children?: ReactNode;
}

/** A plain-language error with an optional Retry button and the raw message tucked away. */
export function ErrorPanel({ error, onRetry, retryLabel = "Try again", busy, children }: ErrorPanelProps) {
  return (
    <div role="alert" className="error-panel">
      <div className="error-panel__icon" aria-hidden="true">
        !
      </div>
      <div className="error-panel__body">
        <p className="error-panel__title">{error.title}</p>
        <p className="error-panel__detail">{error.detail}</p>
        {(onRetry && error.retryable) || children ? (
          <div className="error-panel__actions">
            {onRetry && error.retryable && (
              <button type="button" className="btn btn-primary btn-small" onClick={onRetry} disabled={busy}>
                {busy ? "Retrying…" : retryLabel}
              </button>
            )}
            {children}
          </div>
        ) : null}
        {error.technical && error.technical !== error.detail && (
          <details className="error-panel__tech">
            <summary>Technical details</summary>
            <code>{error.technical}</code>
          </details>
        )}
      </div>
    </div>
  );
}

export default ErrorPanel;
