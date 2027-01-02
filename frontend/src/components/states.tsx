import type { ReactNode } from "react";

/** A grey block that stands where content will appear. Size it with `className`. */
export function Skeleton({ className = "h-4 w-full" }: { className?: string }) {
  return <span aria-hidden className={`skeleton block rounded bg-surface-2 ${className}`} />;
}

/** Placeholder rows for a list or table while it loads. */
export function SkeletonRows({ rows = 5, className = "" }: { rows?: number; className?: string }) {
  return (
    <div role="status" aria-label="Loading" className={`flex flex-col gap-3 ${className}`}>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className={`h-4 ${["w-11/12", "w-9/12", "w-10/12", "w-7/12", "w-8/12"][i % 5]}`} />
      ))}
    </div>
  );
}

/**
 * What a pane shows when it has nothing: says why in a line and offers the next step.
 * Never leave a pane blank or with a lone "Loading".
 */
export function EmptyState({ title, text, action, icon, className = "" }: { title: string; text?: ReactNode; action?: ReactNode; icon?: ReactNode; className?: string }) {
  return (
    <div className={`flex flex-col items-center justify-center gap-3 px-6 py-12 text-center ${className}`}>
      {icon && <span className="text-subtle">{icon}</span>}
      <div className="flex max-w-md flex-col gap-1">
        <p className="text-base font-medium">{title}</p>
        {text && <p className="text-sm text-muted">{text}</p>}
      </div>
      {action}
    </div>
  );
}

/** A failed load: what went wrong, in the server's words, and a way to try again. */
export function ErrorState({ title = "This did not load", error, onRetry, className = "" }: { title?: string; error?: unknown; onRetry?: () => void; className?: string }) {
  const message = error instanceof Error ? error.message : typeof error === "string" ? error : null;
  return (
    <div role="alert" className={`flex flex-col items-center justify-center gap-3 px-6 py-12 text-center ${className}`}>
      <div className="flex max-w-md flex-col gap-1">
        <p className="text-base font-medium">{title}</p>
        {message && <p className="break-words text-sm text-muted">{message}</p>}
      </div>
      {onRetry && (
        <button type="button" onClick={onRetry} className="h-9 rounded-lg border border-control bg-bg px-3.5 text-sm font-medium transition-colors hover:border-subtle hover:bg-surface">
          Try Again
        </button>
      )}
    </div>
  );
}
