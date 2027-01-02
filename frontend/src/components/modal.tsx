"use client";

/** `Modal` lives in dialog.tsx with the other overlays; it is re-exported for older imports. */
export { Modal } from "@/components/dialog";

/** 2px-underline tabs, as everywhere in the app. */
export function Tabs<T extends string>({
  tabs,
  active,
  onChange,
}: {
  tabs: [T, string][];
  active: T;
  onChange: (tab: T) => void;
}) {
  return (
    <div role="tablist" className="flex gap-1 overflow-x-auto border-b border-border px-3">
      {tabs.map(([id, label]) => (
        <button
          key={id}
          type="button"
          role="tab"
          aria-selected={active === id}
          onClick={() => onChange(id)}
          className={`shrink-0 px-3 py-2.5 text-sm transition-colors ${
            active === id ? "font-semibold text-fg shadow-[inset_0_-2px_0_var(--accent)]" : "text-muted hover:text-fg"
          }`}
        >
          {label}
        </button>
      ))}
    </div>
  );
}
