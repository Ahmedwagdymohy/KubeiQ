"use client";

import { useEffect, useId, useRef, useState } from "react";

import { CheckIcon, ChevronDownIcon } from "@/components/icons";

/**
 * The namespace picker: a button that opens a searchable list, "All namespaces" first when the
 * user may see them all. It only shows and reports a choice; where the namespaces come from and
 * what the choice does belong to the page.
 *
 * `value` is the namespace, or "" for all of them. Arrow keys move through the list, Enter picks,
 * Escape closes and gives focus back to the button.
 */
export function NamespacePicker({
  value,
  namespaces,
  allowAll,
  onChange,
  disabled = false,
  loading = false,
  label = "Namespace",
  allLabel = "All namespaces",
  className = "",
}: {
  value: string;
  namespaces: string[];
  /** Offer "All namespaces" (people limited to some namespaces do not get it). */
  allowAll: boolean;
  onChange: (namespace: string) => void;
  disabled?: boolean;
  /** The list is still loading: the menu says so instead of "Nothing matches". */
  loading?: boolean;
  /** What screen readers call the button. */
  label?: string;
  allLabel?: string;
  /** Extra classes for the button, e.g. a width. */
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [cursor, setCursor] = useState(0);
  const ref = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const listId = useId();
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  const q = text.trim().toLowerCase();
  const options = [...(allowAll ? [""] : []), ...namespaces].filter((ns) => !q || (ns || allLabel.toLowerCase()).includes(q));
  const at = Math.min(cursor, Math.max(0, options.length - 1));

  const show = () => {
    setText("");
    setCursor(Math.max(0, options.indexOf(value)));
    setOpen(true);
  };
  const hide = () => {
    setOpen(false);
    button.current?.focus();
  };
  const pick = (ns: string) => {
    onChange(ns);
    hide();
  };
  const move = (to: number) => {
    if (options.length === 0) return;
    const next = (to + options.length) % options.length;
    setCursor(next);
    list.current?.querySelector(`[data-index="${next}"]`)?.scrollIntoView({ block: "nearest" });
  };

  return (
    <div ref={ref} className="relative">
      <button
        ref={button}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${label}: ${value || allLabel}`}
        disabled={disabled}
        onClick={() => (open ? setOpen(false) : show())}
        className={`flex h-8 min-w-44 items-center gap-2 rounded-lg border border-control bg-bg px-2.5 text-sm text-fg transition-colors hover:border-subtle disabled:opacity-50 ${className}`}
      >
        <span className="truncate">{value || allLabel}</span>
        <ChevronDownIcon width={14} height={14} className="ml-auto shrink-0 text-subtle" />
      </button>
      {open && (
        <div className="absolute left-0 top-full z-30 mt-1 flex w-64 flex-col rounded-lg border border-border bg-bg p-1.5 shadow-overlay">
          <input
            autoFocus
            role="combobox"
            aria-expanded
            aria-controls={listId}
            aria-activedescendant={options.length ? `${listId}-${at}` : undefined}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setCursor(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.stopPropagation();
                hide();
              } else if (e.key === "Enter") {
                e.preventDefault();
                if (options[at] !== undefined) pick(options[at]);
              } else if (e.key === "ArrowDown") {
                e.preventDefault();
                move(at + 1);
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                move(at - 1);
              } else if (e.key === "Tab") setOpen(false);
            }}
            placeholder="Find a namespace"
            aria-label="Find a namespace"
            className="mb-1 h-8 rounded-md border border-control bg-bg px-2.5 text-sm focus:border-accent"
          />
          <ul ref={list} id={listId} role="listbox" aria-label={label} className="flex max-h-72 flex-col overflow-y-auto text-sm">
            {options.length === 0 && <li className="px-2.5 py-2 text-muted">{loading ? "Loading namespaces" : "Nothing matches"}</li>}
            {options.map((ns, i) => (
              <li
                key={ns || "*"}
                id={`${listId}-${i}`}
                data-index={i}
                role="option"
                aria-selected={ns === value}
                onMouseDown={(e) => e.preventDefault()}
                onMouseEnter={() => setCursor(i)}
                onClick={() => pick(ns)}
                className={`flex w-full cursor-pointer items-center gap-2 rounded-md px-2.5 py-1.5 text-left ${i === at ? "bg-surface-2" : ""}`}
              >
                <span className={`truncate ${ns ? "" : "text-muted"}`}>{ns || allLabel}</span>
                {ns === value && <CheckIcon width={14} height={14} className="ml-auto shrink-0 text-accent" />}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
