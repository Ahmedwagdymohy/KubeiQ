import type { MapNode, TrafficState, WorkloadCoverage } from "@/lib/api";

/**
 * How network coverage is said, the same on the Cluster Map and in Cluster Security.
 * "Not known" is a state of its own: it never reads as open or as safe.
 */
export type CoverageTone = "warning" | "ok" | "quiet";

export const TRAFFIC: Record<TrafficState, { label: string; tone: CoverageTone; text: string }> = {
  none: { label: "Open to all", tone: "warning", text: "No network policy selects it, so everything is allowed" },
  open: { label: "Open to all", tone: "warning", text: "A policy selects it and allows everything" },
  partial: { label: "Partly open", tone: "warning", text: "Policies cover only some of its pods" },
  limited: { label: "Limited", tone: "ok", text: "Only what its policies allow" },
  denied: { label: "Closed", tone: "ok", text: "Its policies allow nothing" },
  exempt: { label: "Node network", tone: "quiet", text: "It uses the node's network, which network policies do not cover" },
  unknown: { label: "Not known", tone: "quiet", text: "KubeiQ cannot tell" },
};

export const MTLS: Record<NonNullable<WorkloadCoverage["mtls"]>["state"], { label: string; tone: CoverageTone }> = {
  strict: { label: "Required", tone: "ok" },
  permissive: { label: "Optional", tone: "warning" },
  disabled: { label: "Off", tone: "warning" },
  partial: { label: "Differs", tone: "warning" },
  outside: { label: "Not in the mesh", tone: "quiet" },
  unknown: { label: "Not known", tone: "quiet" },
};

export const TONE_CLASS: Record<CoverageTone, string> = { warning: "text-warning", ok: "text-healthy", quiet: "text-subtle" };

const isOpen = (state: TrafficState) => TRAFFIC[state].tone === "warning";

/** Workload coverage by the map's object id ("Deployment/shop/web"). */
export function coverageById(workloads: WorkloadCoverage[]): Map<string, WorkloadCoverage> {
  return new Map(workloads.map((w) => [`${w.kind}/${w.namespace}/${w.name}`, w]));
}

/** One line for a card: a workload's state, or a count for a group. Null when it holds no workload. */
export function coverageLine(nodes: MapNode[], coverage: Map<string, WorkloadCoverage>): { label: string; tone: CoverageTone } | null {
  const found = nodes.map((n) => coverage.get(n.id)).filter((w): w is WorkloadCoverage => Boolean(w));
  if (found.length === 0) return null;
  if (found.length === 1) {
    const [w] = found;
    if (isOpen(w.ingress.state) || !isOpen(w.egress.state)) return TRAFFIC[w.ingress.state];
    return { label: "Outgoing open", tone: "warning" };
  }
  const open = found.filter((w) => isOpen(w.ingress.state)).length;
  if (open) return { label: `${open} of ${found.length} open to all`, tone: "warning" };
  const unknown = found.filter((w) => w.ingress.state === "unknown").length;
  if (unknown) return { label: `${unknown} of ${found.length} not known`, tone: "quiet" };
  return { label: "Limited", tone: "ok" };
}
