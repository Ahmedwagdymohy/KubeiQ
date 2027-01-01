import type { ReactNode } from "react";

import { ErrorState, SkeletonRows } from "@/components/states";
import { PreviewNote } from "@/components/ui";

export const input =
  "h-10 w-full rounded-lg border border-control bg-bg px-3 text-sm text-fg transition-colors placeholder:text-subtle focus:border-accent";
/** A compact control for filter rows and inline numbers; add a width where it needs one. */
export const control =
  "h-8 rounded-lg border border-control bg-bg px-2.5 text-sm text-fg transition-colors placeholder:text-subtle focus:border-accent";
/** A quiet text action at the end of a row: Edit, Test, Hide. */
export const textAction = "text-sm text-subtle transition-colors hover:text-fg disabled:opacity-50";
/** The same, for an action that removes something. */
export const dangerAction = "text-sm text-subtle transition-colors hover:text-danger disabled:opacity-50";

export function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: ReactNode;
  children: ReactNode;
}) {
  return (
    <label className="flex flex-col gap-2">
      <span className="text-sm font-medium text-fg">{label}</span>
      {children}
      {hint && <span className="text-[13px] text-subtle">{hint}</span>}
    </label>
  );
}

/**
 * One settings area: the title and description above the panel that holds the controls, in one
 * centred column. On very wide screens the label moves into a column beside the panel.
 */
export function Section({
  id,
  title,
  description,
  aside,
  preview,
  children,
}: {
  id: string;
  title: string;
  description: string;
  /** What of it has not run on the real thing yet: see `PreviewNote`. */
  preview?: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      className="grid max-w-[880px] scroll-mt-6 gap-x-10 gap-y-4 border-t border-border py-8 first:border-t-0 first:pt-0 2xl:max-w-[1152px] 2xl:grid-cols-[minmax(0,300px)_minmax(0,1fr)]"
    >
      <div className="flex flex-col gap-1.5 2xl:pt-2">
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        <p className="text-sm text-muted">{description}</p>
        {preview && <PreviewNote untried={preview} className="mt-1" />}
        {aside && <div className="mt-3 text-sm text-muted">{aside}</div>}
      </div>
      <div className="min-w-0 rounded-lg border border-border bg-bg p-4 sm:p-5">{children}</div>
    </section>
  );
}

/**
 * What a section shows before its data is there: skeleton rows while it loads, the error with
 * Try Again when it failed. Renders nothing once the query has data.
 */
export function QueryState({
  query,
  rows = 4,
  title,
}: {
  query: { isPending: boolean; isError: boolean; error: unknown; data: unknown; refetch: () => unknown };
  rows?: number;
  title?: string;
}) {
  if (query.data !== undefined) return null;
  if (query.isError) return <ErrorState title={title} error={query.error} onRetry={() => query.refetch()} className="py-8" />;
  if (query.isPending) return <SkeletonRows rows={rows} />;
  return null;
}

/** One choice in a row of choices (`role="radiogroup"` on the parent). */
export function Choice({ selected, onSelect, children }: { selected: boolean; onSelect: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      className={`h-9 rounded-lg border bg-bg px-3.5 text-sm transition-colors ${selected ? "border-accent font-medium text-fg" : "border-control text-muted hover:text-fg"}`}
    >
      {children}
    </button>
  );
}

export function Switch({
  checked,
  onChange,
  label,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className="flex items-center gap-3 text-left text-sm"
    >
      <span
        className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
          checked ? "bg-fg" : "bg-control"
        }`}
      >
        <span
          className={`absolute top-0.5 h-4 w-4 rounded-full bg-bg transition-all ${
            checked ? "left-[18px]" : "left-0.5"
          }`}
        />
      </span>
      <span className="font-medium text-fg">{label}</span>
    </button>
  );
}

/** The one filled action on a screen: the logo cyan. */
export const primaryButton =
  "inline-flex h-9 items-center justify-center gap-2 whitespace-nowrap rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink transition-colors hover:bg-accent-strong active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50";
export const secondaryButton =
  "inline-flex h-9 items-center justify-center gap-2 whitespace-nowrap rounded-lg border border-control bg-bg px-3.5 text-sm font-medium text-fg transition-colors hover:border-subtle hover:bg-surface active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50";
