"use client";

import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

import { CheckIcon, CloseIcon } from "@/components/icons";

type Toast = { id: number; text: string; tone: "ok" | "error" };
type Notify = ((text: string) => void) & { error: (text: string) => void };

let nextId = 1;
const noop = Object.assign(() => undefined, { error: () => undefined }) as Notify;
const ToastContext = createContext<Notify>(noop);

/**
 * Short confirmations that clear themselves: "Copied", "Saved", "Applied".
 * `const toast = useToast(); toast("Saved"); toast.error("Could not save")`.
 * Errors stay until dismissed; a result that needs reading belongs in the page, not here.
 */
export function useToast() {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const dismiss = useCallback((id: number) => setToasts((list) => list.filter((t) => t.id !== id)), []);
  const push = useCallback(
    (text: string, tone: Toast["tone"]) => {
      const id = nextId++;
      setToasts((list) => [...list.slice(-2), { id, text, tone }]);
      if (tone === "ok") setTimeout(() => dismiss(id), 2600);
    },
    [dismiss],
  );
  const notify = useMemo<Notify>(
    () => Object.assign((text: string) => push(text, "ok"), { error: (text: string) => push(text, "error") }),
    [push],
  );
  return (
    <ToastContext.Provider value={notify}>
      {children}
      <div aria-live="polite" role="status" className="pointer-events-none fixed inset-x-0 bottom-4 z-[60] flex flex-col items-center gap-2 px-4">
        {toasts.map((t) => (
          <div
            key={t.id}
            className={`toast-in pointer-events-auto flex max-w-[min(480px,100%)] items-center gap-2.5 rounded-lg border px-3.5 py-2.5 text-sm shadow-overlay ${
              t.tone === "error" ? "border-danger/40 bg-danger-soft text-danger" : "border-border bg-bg text-fg"
            }`}
          >
            {t.tone === "ok" && <CheckIcon className="shrink-0 text-healthy" />}
            <span className="min-w-0 break-words">{t.text}</span>
            {t.tone === "error" && (
              <button type="button" onClick={() => dismiss(t.id)} aria-label="Dismiss" className="shrink-0 rounded p-0.5 hover:bg-danger/10">
                <CloseIcon width={14} height={14} />
              </button>
            )}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}
