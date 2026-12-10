import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";

export type ToastTone = "success" | "error" | "info";

export interface ToastOptions {
  tone?: ToastTone;
  /** Optional button, e.g. { label: "Undo", onClick }. */
  action?: { label: string; onClick: () => void };
  /** Milliseconds before it hides; errors stay a little longer by default. */
  duration?: number;
}

interface ToastItem extends Required<Pick<ToastOptions, "tone" | "duration">> {
  id: number;
  message: string;
  action?: ToastOptions["action"];
}

type Show = (message: string, opts?: ToastOptions) => void;

const ToastContext = createContext<Show>(() => {});

/** `const toast = useToast(); toast("Saved", { tone: "success" })` */
export function useToast(): Show {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextId = useRef(1);

  const dismiss = useCallback((id: number) => setItems((prev) => prev.filter((t) => t.id !== id)), []);

  const show = useCallback<Show>((message, opts = {}) => {
    const tone = opts.tone ?? "info";
    const item: ToastItem = {
      id: nextId.current++,
      message,
      tone,
      action: opts.action,
      duration: opts.duration ?? (tone === "error" ? 7000 : opts.action ? 6000 : 3500),
    };
    // Keep at most three on screen.
    setItems((prev) => [...prev.slice(-2), item]);
  }, []);

  return (
    <ToastContext.Provider value={show}>
      {children}
      <div className="toast-region" role="region" aria-label="Notifications">
        {items.map((t) => (
          <Toast key={t.id} item={t} onDismiss={dismiss} />
        ))}
      </div>
    </ToastContext.Provider>
  );
}

const ICON: Record<ToastTone, string> = { success: "✓", error: "!", info: "i" };

function Toast({ item, onDismiss }: { item: ToastItem; onDismiss: (id: number) => void }) {
  const [paused, setPaused] = useState(false);
  useEffect(() => {
    if (paused) return;
    const t = setTimeout(() => onDismiss(item.id), item.duration);
    return () => clearTimeout(t);
  }, [paused, item, onDismiss]);

  return (
    <div
      className={`toast toast--${item.tone}`}
      role={item.tone === "error" ? "alert" : "status"}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
    >
      <span className="toast__icon" aria-hidden="true">
        {ICON[item.tone]}
      </span>
      <span className="toast__message">{item.message}</span>
      {item.action && (
        <button
          type="button"
          className="toast__action"
          onClick={() => {
            item.action?.onClick();
            onDismiss(item.id);
          }}
        >
          {item.action.label}
        </button>
      )}
      <button type="button" className="toast__close" aria-label="Dismiss" onClick={() => onDismiss(item.id)}>
        ×
      </button>
    </div>
  );
}
