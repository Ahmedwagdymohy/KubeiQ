"use client";


import { CloseIcon } from "@/components/icons";
import { KubeIcon, kindLabel } from "@/components/map/kube-icon";
import { ManagedByLine, useGitOpsOwner } from "@/components/shared/managed-by";
import { ProductLink } from "@/components/shared/product-link";
import { Dot } from "@/components/ui";
import { CoverageFacts } from "@/components/shared/coverage";
import { useAccess } from "@/hooks/use-access";
import { useProducts } from "@/hooks/use-products";
import type { ClusterMap, MapNode, WorkloadCoverage } from "@/lib/api";
import { logsLink, managerLink } from "@/lib/map/links";

const secondary = "rounded-lg border border-control px-3 py-2 text-center text-sm font-medium text-fg transition-colors hover:bg-surface";

const STATUS = {
  healthy: { tone: "healthy", label: "Healthy" },
  warning: { tone: "warning", label: "Needs attention" },
  error: { tone: "critical", label: "Broken" },
} as const;

/** A policy can cover every pod of a namespace; the panel names this many. */
const MAX_RELATED = 50;

export function DetailsPanel({
  node,
  map,
  onSelect,
  onClose,
  coverage = null,
  bare = false,
}: {
  node: MapNode;
  map: ClusterMap;
  onSelect: (id: string) => void;
  onClose: () => void;
  /** What protects its traffic, while the Network layer is on. */
  coverage?: WorkloadCoverage | null;
  /** Inside a sheet, which has its own title and close button. */
  bare?: boolean;
}) {
  const byId = new Map(map.nodes.map((n) => [n.id, n]));
  const related = map.edges
    .filter((e) => e.source === node.id || e.target === node.id)
    .map((e) => byId.get(e.source === node.id ? e.target : e.source))
    .filter((n): n is MapNode => Boolean(n));
  const listed = related.slice(0, MAX_RELATED);
  const status = STATUS[node.status];
  const { can } = useAccess();
  const { has } = useProducts();
  const investigate =
    has("doctor") &&
    node.investigate &&
    can("investigate", map.cluster_id, node.namespace) &&
    `/doctor?cluster=${encodeURIComponent(map.cluster_id)}` +
      `&namespace=${encodeURIComponent(node.namespace ?? "")}` +
      `&focus=${encodeURIComponent(node.investigate)}`;

  const manager = has("manager") && managerLink(map.cluster_id, node);
  const owner = useGitOpsOwner(map.cluster_id, node.kind, node.namespace ?? null, node.name);
  const logs = has("manager") && can("logs", map.cluster_id, node.namespace) && logsLink(map.cluster_id, node);

  return (
    <aside className={`flex w-full flex-col bg-bg ${bare ? "" : "h-full overflow-y-auto border-l border-border"}`}>
      {bare ? (
        <p className="px-5 pt-4 text-sm text-subtle">
          {kindLabel(node.kind)}
          {node.namespace ? ` in ${node.namespace}` : ""}
        </p>
      ) : (
        <div className="flex items-start gap-3 border-b border-border p-5">
          <KubeIcon
            kind={node.kind}
            size={36}
            className={node.status === "healthy" ? "text-healthy" : node.status === "error" ? "text-danger" : "text-warning"}
          />
          <div className="flex min-w-0 flex-1 flex-col">
            <h2 className="break-words font-semibold">{node.name}</h2>
            <p className="text-sm text-subtle">
              {kindLabel(node.kind)}
              {node.namespace ? ` in ${node.namespace}` : ""}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close details"
            className="rounded p-1 text-subtle transition-colors hover:bg-surface-2 hover:text-fg"
          >
            <CloseIcon width={18} height={18} />
          </button>
        </div>
      )}

      <div className="flex flex-col gap-6 p-5">
        <div className="flex flex-col gap-3">
          <span className="flex items-center gap-2 text-sm text-muted">
            <Dot tone={status.tone} /> {status.label}
          </span>
          {node.reason && <p className="font-medium text-fg">{node.reason}</p>}
          {investigate && (
            <ProductLink
              href={investigate}
              className="mt-1 rounded-lg bg-accent px-4 py-2.5 text-center text-sm font-semibold text-accent-ink transition-colors hover:bg-accent-strong"
            >
              Investigate with Cluster Doctor
            </ProductLink>
          )}
          {investigate && (
            <p className="text-xs text-subtle">Get the root cause and the exact commands to fix it</p>
          )}
          {(manager || logs) && (
            <div className="flex flex-wrap gap-2">
              {manager && (
                <ProductLink href={manager} className={`${secondary} flex-1`}>
                  Open in Cluster Manager
                </ProductLink>
              )}
              {logs && (
                <ProductLink href={logs} className={secondary}>
                  Logs
                </ProductLink>
              )}
            </div>
          )}
        </div>

        {owner.data && (
          <div className="flex flex-col gap-2 text-sm">
            <p className="font-medium text-muted">Delivered by</p>
            <ManagedByLine cluster={map.cluster_id} owner={owner.data} />
          </div>
        )}

        {coverage && (
          <div className="flex flex-col gap-3">
            <p className="text-sm font-medium text-muted">Network</p>
            <CoverageFacts workload={coverage} />
          </div>
        )}

        {Object.keys(node.facts).length > 0 && (
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
            {Object.entries(node.facts).map(([key, value]) => (
              <div key={key} className="contents">
                <dt className="text-subtle">{key}</dt>
                <dd className="break-words text-fg">{value}</dd>
              </div>
            ))}
          </dl>
        )}

        {related.length > 0 && (
          <div className="flex flex-col gap-2">
            <p className="text-sm font-medium text-muted">Connected</p>
            <ul className="flex flex-col">
              {listed.map((r) => (
                <li key={r.id}>
                  <button
                    type="button"
                    onClick={() => onSelect(r.id)}
                    className="flex w-full items-center gap-3 rounded-md px-2 py-1.5 text-left text-sm transition-colors hover:bg-surface"
                  >
                    <Dot tone={STATUS[r.status].tone} />
                    <span className="min-w-0 flex-1 truncate">{r.name}</span>
                    <span className="text-xs text-subtle">{kindLabel(r.kind)}</span>
                  </button>
                </li>
              ))}
            </ul>
            {related.length > listed.length && <p className="px-2 text-sm text-subtle">and {related.length - listed.length} more</p>}
          </div>
        )}

        {Object.keys(node.labels).length > 0 && (
          <div className="flex flex-col gap-2">
            <p className="text-sm font-medium text-muted">Labels</p>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(node.labels)
                .filter(([k]) => k !== "pod-template-hash")
                .map(([k, v]) => (
                  <code key={k} className="rounded bg-surface-2 px-1.5 py-0.5 font-mono text-xs text-muted">
                    {k}={v}
                  </code>
                ))}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}
