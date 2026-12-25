import type { WorkloadCoverage } from "@/lib/api";
import { LockIcon, UnlockIcon } from "@/components/icons";
import { MTLS, TONE_CLASS, TRAFFIC, type CoverageTone } from "@/lib/network";

/** A state in words with a lock beside it: closed, open, or none when there is nothing to say. */
export function CoverageLabel({ label, tone, className = "" }: { label: string; tone: CoverageTone; className?: string }) {
  return (
    <span className={`inline-flex min-w-0 items-center gap-1 ${TONE_CLASS[tone]} ${className}`}>
      {tone === "warning" && <UnlockIcon width={12} height={12} className="shrink-0" />}
      {tone === "ok" && <LockIcon width={12} height={12} className="shrink-0" />}
      <span className="truncate">{label}</span>
    </span>
  );
}

/** What protects one workload: each direction with its policies, and mutual TLS when there is Istio. */
export function CoverageFacts({ workload }: { workload: WorkloadCoverage }) {
  const rows = [
    ["Incoming", workload.ingress],
    ["Outgoing", workload.egress],
  ] as const;
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-3 text-sm">
      {rows.map(([name, d]) => (
        <div key={name} className="contents">
          <dt className="text-subtle">{name}</dt>
          <dd className="flex flex-col gap-0.5">
            <CoverageLabel {...TRAFFIC[d.state]} />
            <span className="text-[13px] text-muted">{d.note ?? TRAFFIC[d.state].text}</span>
            {d.policies.length > 0 && <span className="break-words text-[13px] text-subtle">{d.policies.join(", ")}</span>}
          </dd>
        </div>
      ))}
      {workload.mtls && (
        <div className="contents">
          <dt className="text-subtle">Mutual TLS</dt>
          <dd className="flex flex-col gap-0.5">
            <CoverageLabel {...MTLS[workload.mtls.state]} />
            <span className="text-[13px] text-muted">{mtlsText(workload)}</span>
          </dd>
        </div>
      )}
    </dl>
  );
}

function mtlsText({ mtls }: WorkloadCoverage) {
  if (!mtls) return null;
  if (mtls.note) return mtls.note;
  if (mtls.source === "default") return "No PeerAuthentication sets it, so plain text is accepted";
  return `Set for the ${mtls.source}`;
}
