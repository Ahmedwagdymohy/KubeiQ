import type { SecuritySeverity } from "@/lib/api";

const PILL: Record<SecuritySeverity, string> = {
  critical: "bg-danger-soft text-danger",
  high: "text-danger ring-1 ring-inset ring-danger/40",
  medium: "bg-warning-soft text-warning",
  low: "bg-surface-2 text-muted",
};

/** Severity as a word in a pill: never colour alone. */
export function SeverityPill({ severity }: { severity: SecuritySeverity }) {
  return (
    <span className={`inline-flex h-5 w-fit shrink-0 items-center rounded px-1.5 text-xs font-semibold capitalize ${PILL[severity]}`}>
      {severity}
    </span>
  );
}
