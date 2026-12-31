"use client";

import { useQuery } from "@tanstack/react-query";

import { Terminal } from "@/components/ui";
import { securityApi } from "@/lib/security-api";

/** Next to a CVE: whether a workload loads the vulnerable package while it runs. */
export function LoadedTag({ loaded }: { loaded: boolean | null | undefined }) {
  if (loaded == null) return null;
  return loaded ? (
    <span className="inline-flex h-5 w-fit shrink-0 items-center rounded px-1.5 text-xs font-semibold text-danger ring-1 ring-inset ring-danger/40">
      Loaded
    </span>
  ) : (
    <span className="inline-flex h-5 w-fit shrink-0 items-center rounded px-1.5 text-xs text-subtle ring-1 ring-inset ring-border">Not loaded</span>
  );
}

const VEX = { not_affected: "Not affected", fixed: "Fixed", under_investigation: "Under investigation", affected: "Affected" };

/** Next to a CVE: what the image's maker stated about it in a VEX document. */
export function VexTag({ status, note }: { status: keyof typeof VEX | null | undefined; note?: string | null }) {
  if (!status) return null;
  return (
    <span title={note ?? undefined} className="inline-flex h-5 w-fit shrink-0 items-center rounded px-1.5 text-xs text-subtle ring-1 ring-inset ring-border">
      {VEX[status]} (VEX)
    </span>
  );
}

/**
 * Above the vulnerabilities: how many are in packages that are loaded at runtime, from the
 * Kubescape node agent when the cluster runs it. Without it, how to add it; KubeiQ installs nothing.
 */
export function InUseLine({ cluster }: { cluster: string }) {
  const data = useQuery({ queryKey: ["security-in-use", cluster], queryFn: () => securityApi.inUse(cluster) });
  if (!data.data) return null;
  const { usage, command } = data.data;
  if (usage?.state === "ready") {
    const known = usage.loaded + usage.not_loaded;
    return (
      <p className="rounded-lg bg-surface px-4 py-3 text-sm text-muted">
        <span className="font-semibold text-fg">
          {usage.loaded} of {known + usage.unknown}
        </span>{" "}
        vulnerabilities are in packages a workload loads at runtime. {usage.not_loaded} are not loaded and rank last
        {usage.unknown > 0 ? `; ${usage.unknown} are in workloads the node agent has no result for yet` : ""}.
      </p>
    );
  }
  if (usage && usage.state !== "not_installed") {
    return <p className="rounded-lg bg-surface px-4 py-3 text-sm text-muted">Runtime use is not known for this scan. {usage.note}</p>;
  }
  return (
    <details className="rounded-lg bg-surface px-4 py-3 text-sm">
      <summary className="cursor-pointer text-muted">
        Rank by what is loaded at runtime <span className="text-subtle">(needs the Kubescape node agent)</span>
      </summary>
      <div className="flex flex-col gap-3 pt-3 text-muted">
        <p>
          Most vulnerable packages in an image are never loaded. The Kubescape node agent records which ones each workload loads; KubeiQ
          reads that and moves the rest down. It is an eBPF agent that runs on every node, so you install it, not KubeiQ. Results appear
          after its learning period, on the next scan.
        </p>
        <Terminal commands={[command]} />
      </div>
    </details>
  );
}
