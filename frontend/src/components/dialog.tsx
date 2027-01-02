"use client";

import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";

import { CloseIcon } from "@/components/icons";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

let openDialogs = 0;

/**
 * The one dialog in the app. Every overlay is built on it: modals, side panels, the command
 * palette, confirmations. It keeps focus inside while open, gives it back to what opened it,
 * stops the page behind from scrolling, and closes on Escape or a click outside.
 *
 * `placement`: "center" (a modal, full screen on a phone), "top" (the palette), "right" (a
 * panel that slides over the page) or "sheet" (a bottom sheet for details on narrow screens).
 */
export function Dialog({
  label,
  labelledBy,
  onClose,
  children,
  placement = "center",
  className = "",
  initialFocus,
  dismissable = true,
}: {
  label?: string;
  labelledBy?: string;
  onClose: () => void;
  children: ReactNode;
  placement?: "center" | "top" | "right" | "sheet";
  className?: string;
  /** Selector inside the dialog to focus first; default is the first focusable element. */
  initialFocus?: string;
  /** False while a change is being sent: Escape and outside clicks wait. */
  dismissable?: boolean;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const node = panel.current;
    const first = (initialFocus && node?.querySelector<HTMLElement>(initialFocus)) || node?.querySelector<HTMLElement>(FOCUSABLE) || node;
    first?.focus();
    openDialogs += 1;
    document.documentElement.style.overflow = "hidden";
    return () => {
      openDialogs -= 1;
      if (openDialogs === 0) document.documentElement.style.overflow = "";
      if (opener && document.contains(opener)) opener.focus();
    };
    // Focus moves once, when the dialog opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "Escape" && dismissable) {
      event.stopPropagation();
      close.current();
      return;
    }
    if (event.key !== "Tab" || !panel.current) return;
    const items = [...panel.current.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.offsetParent !== null || el === document.activeElement);
    if (items.length === 0) {
      event.preventDefault();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === panel.current)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const frame = {
    center: "items-stretch justify-center sm:items-start sm:px-4 sm:pt-[8vh]",
    top: "items-start justify-center px-3 pt-[10vh]",
    right: "items-stretch justify-end",
    sheet: "items-end justify-center",
  }[placement];

  return (
    <div
      className={`fixed inset-0 z-50 flex bg-overlay ${frame}`}
      onMouseDown={(e) => dismissable && e.target === e.currentTarget && close.current()}
      onKeyDown={onKeyDown}
    >
      <div ref={panel} role="dialog" aria-modal="true" aria-label={labelledBy ? undefined : label} aria-labelledby={labelledBy} tabIndex={-1} className={`outline-none ${className}`}>
        {children}
      </div>
    </div>
  );
}

/** A titled dialog over the page. Full screen on a phone. */
export function Modal({
  title,
  description,
  onClose,
  children,
  wide = false,
}: {
  title: string;
  description?: ReactNode;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
}) {
  const id = useId();
  return (
    <Dialog
      labelledBy={id}
      onClose={onClose}
      className={`flex max-h-full w-full flex-col overflow-hidden bg-bg shadow-overlay sm:max-h-[84vh] sm:rounded-xl sm:border sm:border-border ${wide ? "sm:max-w-[760px]" : "sm:max-w-[560px]"}`}
    >
      <div className="flex items-start gap-4 border-b border-border px-5 py-4">
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <h2 id={id} className="text-lg font-semibold tracking-tight">
            {title}
          </h2>
          {description && <p className="text-sm text-muted">{description}</p>}
        </div>
        <button type="button" onClick={onClose} aria-label="Close" className="rounded-md p-1 text-subtle transition-colors hover:bg-surface-2 hover:text-fg">
          <CloseIcon width={18} height={18} />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
    </Dialog>
  );
}

/**
 * Details that sit beside the page on wide screens open as a sheet below the breakpoint, so
 * nothing disappears on a phone. Slides up from the bottom, at most 85% of the screen.
 */
export function Sheet({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const id = useId();
  return (
    <Dialog labelledBy={id} onClose={onClose} placement="sheet" className="flex max-h-[85vh] w-full flex-col overflow-hidden rounded-t-xl border-t border-border bg-bg shadow-overlay sm:max-w-[640px] sm:rounded-xl sm:border sm:mb-[8vh]">
      <div className="flex items-center gap-3 border-b border-border px-4 py-3">
        <h2 id={id} className="min-w-0 flex-1 truncate text-base font-semibold">
          {title}
        </h2>
        <button type="button" onClick={onClose} aria-label="Close" className="rounded-md p-1 text-subtle transition-colors hover:bg-surface-2 hover:text-fg">
          <CloseIcon width={18} height={18} />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
    </Dialog>
  );
}

export type ConfirmOptions = {
  /** A question: "Remove staging?" */
  title: string;
  /** What happens if they say yes, in a sentence. */
  text?: ReactNode;
  /** The verb on the button: "Remove". */
  action: string;
  danger?: boolean;
};

const ConfirmContext = createContext<(options: ConfirmOptions) => Promise<boolean>>(async () => false);

/** `const confirm = useConfirm(); if (await confirm({ title, action })) ...` */
export function useConfirm() {
  return useContext(ConfirmContext);
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [pending, setPending] = useState<(ConfirmOptions & { resolve: (ok: boolean) => void }) | null>(null);
  const id = useId();
  const confirm = useCallback((options: ConfirmOptions) => new Promise<boolean>((resolve) => setPending({ ...options, resolve })), []);
  const answer = (ok: boolean) => {
    pending?.resolve(ok);
    setPending(null);
  };
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {pending && (
        <Dialog labelledBy={id} onClose={() => answer(false)} initialFocus="[data-cancel]" className="m-auto flex w-[calc(100%-2rem)] max-w-[420px] flex-col gap-4 rounded-xl border border-border bg-bg p-5 shadow-overlay sm:mt-[18vh]">
          <div className="flex flex-col gap-1.5">
            <h2 id={id} className="text-base font-semibold">
              {pending.title}
            </h2>
            {pending.text && <p className="text-sm text-muted">{pending.text}</p>}
          </div>
          <div className="flex justify-end gap-2">
            <button type="button" data-cancel onClick={() => answer(false)} className="h-9 rounded-lg border border-control px-3.5 text-sm font-medium transition-colors hover:border-subtle hover:bg-surface">
              Cancel
            </button>
            <button
              type="button"
              onClick={() => answer(true)}
              className={`h-9 rounded-lg px-3.5 text-sm font-semibold transition-[background-color,opacity] ${pending.danger === false ? "bg-accent text-accent-ink hover:bg-accent-strong" : "bg-danger text-accent-ink hover:opacity-90"}`}
            >
              {pending.action}
            </button>
          </div>
        </Dialog>
      )}
    </ConfirmContext.Provider>
  );
}
