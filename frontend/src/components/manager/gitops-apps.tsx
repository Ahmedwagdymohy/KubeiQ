"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type ReactNode } from "react";

import { CloseIcon } from "@/components/icons";
import { StatusPill } from "@/components/manager/columns";
import { control, secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Preview, Terminal, TimeAgo } from "@/components/ui";
import {
  appRank,
  gitopsApi,
  healthStatus,
  repoHref,
  repoName,
  shortRevision,
  syncStatus,
  TOOL_NAME,
  type GitOpsApp,
  type GitOpsResource,
  type GitOpsTool,
} from "@/lib/gitops";

type Selected = { namespace: string | null; name: string };

/** An app is selected as "Kind:name" in its namespace: two kinds can share a name. */
const keyOf = (app: GitOpsApp) => `${app.kind}:${app.name}`;

const KIND_PATHS: Record<string, string> = {
  Deployment: "apps/v1/deployments",
  StatefulSet: "apps/v1/statefulsets",
  DaemonSet: "apps/v1/daemonsets",
  Service: "core/v1/services",
  ConfigMap: "core/v1/configmaps",
  Ingress: "networking.k8s.io/v1/ingresses",
  Job: "batch/v1/jobs",
  CronJob: "batch/v1/cronjobs",
  ServiceAccount: "core/v1/serviceaccounts",
  HorizontalPodAutoscaler: "autoscaling/v2/horizontalpodautoscalers",
  PersistentVolumeClaim: "core/v1/persistentvolumeclaims",
  NetworkPolicy: "networking.k8s.io/v1/networkpolicies",
  Namespace: "core/v1/namespaces",
};

function useApps(cluster: string, namespace: string | null) {
  return useQuery({
    queryKey: ["gitops", "apps", cluster, namespace],
    queryFn: () => gitopsApi.apps(cluster, namespace),
    refetchInterval: 30_000,
  });
}

function ForbiddenNotice({ tools }: { tools: GitOpsTool[] }) {
  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-border bg-surface p-4 text-sm">
      <p className="font-medium">{tools.map((t) => TOOL_NAME[t]).join(" and ")} Cannot Be Read Yet</p>
      <p className="max-w-3xl text-muted">
        This cluster was connected before KubeiQ read GitOps tools. Apply the read-only access again from Settings, Clusters, and its apps show here. Nothing else changes
      </p>
    </div>
  );
}

const cell = "px-2.5 py-2.5 first:pl-4 last:pr-4 sm:px-4 sm:first:pl-5 sm:last:pr-5";

function Revision({ app }: { app: GitOpsApp }) {
  const short = shortRevision(app.revision);
  if (!short) return <span className="text-subtle">Unknown</span>;
  return (
    <span className="font-mono text-[13px]" title={app.revision ?? undefined}>
      {short}
    </span>
  );
}

function Row({ app, wide, active, onSelect }: { app: GitOpsApp; wide: string; active: boolean; onSelect: () => void }) {
  const sync = syncStatus(app.sync);
  const health = healthStatus(app.health);
  const drifted = app.resources.filter((r) => r.sync === "out_of_sync").length;
  const source = app.source.chart && app.source.kind !== "git" ? app.source.chart : [repoName(app.source.repo), app.source.path].filter(Boolean).join(" · ");
  return (
    <tr onClick={onSelect} className={`cursor-pointer transition-colors ${active ? "bg-surface-2" : "hover:bg-surface"}`}>
      <td className={`${cell} max-w-64 font-medium`}>
        <button type="button" aria-pressed={active} className="block max-w-full truncate text-left" title={app.name}>
          {app.name}
        </button>
      </td>
      <td className={`${cell} ${wide} whitespace-nowrap text-muted`}>
        {TOOL_NAME[app.tool]}
        {app.kind !== "Application" && <span className="text-subtle"> · {app.kind}</span>}
      </td>
      <td className={`${cell} whitespace-nowrap`}>
        <span className="flex items-center gap-2">
          <StatusPill text={sync.label} tone={sync.tone} />
          {drifted > 0 && (
            <span className="text-xs tabular-nums text-warning" title="Objects that differ from Git">
              {drifted} differ
            </span>
          )}
        </span>
      </td>
      <td className={`${cell} whitespace-nowrap`}>
        <StatusPill text={health.label} tone={health.tone} />
      </td>
      <td className={`${cell} ${wide} whitespace-nowrap`}>
        <Revision app={app} />
      </td>
      <td className={`${cell} ${wide} max-w-72 truncate text-muted`} title={source || undefined}>
        {source || <span className="text-subtle">Unknown</span>}
      </td>
      <td className={`${cell} ${wide} whitespace-nowrap text-right text-muted`}>{app.synced_at ? <TimeAgo value={app.synced_at} /> : <span className="text-subtle">Unknown</span>}</td>
    </tr>
  );
}

/** What Argo CD and Flux deliver to a cluster, the apps that need attention first. */
export function GitOpsApps({
  cluster,
  namespace,
  selected,
  allNamespaces,
  onSelect,
  onNamespace,
}: {
  cluster: string;
  namespace: string | null;
  selected: Selected | null;
  allNamespaces: boolean;
  onSelect: (selected: Selected) => void;
  onNamespace: (namespace: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const list = useApps(cluster, namespace);
  const q = filter.trim().toLowerCase();
  const all = [...(list.data?.apps ?? [])].sort((a, b) => appRank(a) - appRank(b) || a.name.localeCompare(b.name));
  const rows = q ? all.filter((a) => a.name.toLowerCase().includes(q) || (a.source.repo ?? "").toLowerCase().includes(q)) : all;
  const attention = all.filter((a) => appRank(a) === 0).length;
  const head = "whitespace-nowrap px-2.5 py-2 font-medium first:pl-4 last:pr-4 sm:px-4 sm:first:pl-5 sm:last:pr-5";
  const wide = selected ? "hidden 2xl:table-cell" : "hidden md:table-cell";
  const installed = list.data ? list.data.tools.length + list.data.forbidden.length > 0 : false;
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-2.5 sm:px-5">
        <h2 className="font-semibold">GitOps</h2>
        <Preview untried="on a team's own Argo CD or Flux, only on a test cluster" />
        {list.data && <span className="text-sm tabular-nums text-subtle">{q ? `${rows.length} of ${all.length}` : all.length}</span>}
        {attention > 0 && <span className="text-sm text-danger">{attention} failed or degraded</span>}
        <input
          type="search"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter by name or repository"
          aria-label="Filter by name or repository"
          className={`${control} ml-auto w-48 sm:w-64`}
        />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {list.error && !list.data && <ErrorState title="The GitOps apps did not load" error={list.error} onRetry={() => list.refetch()} />}
        {list.isPending && <SkeletonRows rows={10} className="p-6" />}
        {list.data && list.data.forbidden.length > 0 && (
          <div className="p-4 sm:px-5">
            <ForbiddenNotice tools={list.data.forbidden} />
          </div>
        )}
        {list.data && rows.length === 0 && list.data.forbidden.length === 0 && (
          <EmptyState
            title={q ? "Nothing Matches" : installed ? "No Apps Here" : "No GitOps Tool Found"}
            text={
              q
                ? `No app here has "${filter.trim()}" in its name or repository`
                : installed
                  ? `${list.data.tools.map((t) => TOOL_NAME[t]).join(" and ")} delivers nothing ${namespace ? `to ${namespace}` : "that you may see"}`
                  : "This cluster has neither Argo CD nor Flux. When one is installed, its apps show here with their sync state and the commit in the cluster"
            }
            action={
              !q && installed && namespace && allNamespaces ? (
                <button type="button" className={secondaryButton} onClick={() => onNamespace("")}>
                  Show All Namespaces
                </button>
              ) : undefined
            }
          />
        )}
        {rows.length > 0 && (
          <table className="w-full text-left text-sm">
            <thead className="sticky top-0 z-10 border-b border-border bg-bg text-xs text-subtle">
              <tr>
                <th className={head}>Name</th>
                <th className={`${head} ${wide}`}>Tool</th>
                <th className={head} title="Whether the cluster holds what Git says">
                  Sync
                </th>
                <th className={head}>Health</th>
                <th className={`${head} ${wide}`} title="The commit or chart version the cluster holds">
                  Revision
                </th>
                <th className={`${head} ${wide}`}>Source</th>
                <th className={`${head} ${wide} text-right`}>Last Sync</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/70">
              {rows.map((a) => (
                <Row
                  key={`${a.namespace}/${keyOf(a)}`}
                  app={a}
                  wide={wide}
                  active={selected?.name === keyOf(a) && selected.namespace === a.namespace}
                  onSelect={() => onSelect({ namespace: a.namespace, name: keyOf(a) })}
                />
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function Section({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2.5">
      <div className="flex flex-col gap-0.5">
        <h3 className="text-sm font-medium text-muted">{title}</h3>
        {note && <p className="text-sm text-subtle">{note}</p>}
      </div>
      {children}
    </section>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[120px_minmax(0,1fr)] gap-4 py-2 text-sm">
      <span className="text-subtle">{label}</span>
      <span className="min-w-0 break-words">{children}</span>
    </div>
  );
}

function ResourceRow({ cluster, resource }: { cluster: string; resource: GitOpsResource }) {
  const path = KIND_PATHS[resource.kind];
  const href = path
    ? `/manager?${new URLSearchParams({ cluster, kind: path, name: resource.name, ...(resource.namespace ? { namespace: resource.namespace, in: resource.namespace } : {}) })}`
    : null;
  const differs = resource.sync === "out_of_sync";
  const health = resource.health && resource.health !== "healthy" ? healthStatus(resource.health) : null;
  return (
    <li className="flex items-start gap-3 px-4 py-2.5 text-sm">
      <div className="flex min-w-0 flex-1 flex-col">
        {href ? (
          <Link href={href} className="break-all font-medium hover:underline">
            {resource.name}
          </Link>
        ) : (
          <span className="break-all font-medium">{resource.name}</span>
        )}
        <span className="break-words text-subtle">
          {resource.kind}
          {resource.namespace ? ` in ${resource.namespace}` : ", cluster-wide"}
        </span>
        {resource.message && <span className="break-words text-muted">{resource.message}</span>}
      </div>
      <span className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
        {differs && <StatusPill text="Differs from Git" tone="warning" />}
        {health && <StatusPill text={health.label} tone={health.tone} />}
      </span>
    </li>
  );
}

/** How to look at the difference and bring the cluster back to Git, with the tool's own CLI. */
function commandsFor(app: GitOpsApp): string[] {
  if (app.tool === "argocd") return [`argocd app diff ${app.name}`, `argocd app sync ${app.name}`];
  const kind = app.kind === "HelmRelease" ? "helmrelease" : "kustomization";
  return [`flux get ${kind} ${app.name} -n ${app.namespace}`, `flux reconcile ${kind} ${app.name} -n ${app.namespace} --with-source`];
}

function Body({ cluster, app }: { cluster: string; app: GitOpsApp }) {
  const sync = syncStatus(app.sync);
  const health = healthStatus(app.health);
  const href = repoHref(app.source.repo);
  const differ = app.resources.filter((r) => r.sync === "out_of_sync");
  const rest = app.resources.filter((r) => r.sync !== "out_of_sync");
  const tool = TOOL_NAME[app.tool];
  return (
    <div className="flex flex-col gap-6 p-6">
      {app.message && (app.sync === "failed" || app.health === "degraded" || app.health === "missing" || app.sync === "progressing") && (
        <div className={`flex flex-col gap-1 rounded-lg border p-4 text-sm ${app.sync === "progressing" ? "border-border bg-surface" : "border-danger/30 bg-danger/5"}`}>
          <p className="font-medium">{app.sync === "failed" ? `${tool} could not apply the last revision` : app.sync === "progressing" ? `${tool} is working on it` : `${tool} reports a problem`}</p>
          <p className="break-words text-muted">{app.message}</p>
        </div>
      )}
      <div className="flex flex-col divide-y divide-border">
        <Fact label="Sync">
          <StatusPill text={sync.label} tone={sync.tone} />
        </Fact>
        <Fact label="Health">
          <StatusPill text={health.label} tone={health.tone} />
        </Fact>
        <Fact label="Revision">
          {app.revision ? (
            <span className="font-mono text-[13px]" title={app.revision}>
              {shortRevision(app.revision)}
            </span>
          ) : (
            "Unknown"
          )}
          {app.wanted && (
            <span className="text-warning">
              {" "}
              · tried <span className="font-mono text-[13px]">{shortRevision(app.wanted)}</span>
            </span>
          )}
        </Fact>
        {app.synced_at && (
          <Fact label="Last sync">
            <TimeAgo value={app.synced_at} />
          </Fact>
        )}
        <Fact label="Source">
          {app.source.repo ? (
            href ? (
              <a href={href} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                {repoName(app.source.repo)}
              </a>
            ) : (
              repoName(app.source.repo)
            )
          ) : (
            "Unknown"
          )}
          {app.source.chart && <span className="text-muted"> · chart {app.source.chart}</span>}
        </Fact>
        {app.source.path && (
          <Fact label="Path">
            <span className="font-mono text-[13px]">{app.source.path}</span>
          </Fact>
        )}
        {app.source.target && <Fact label="Follows">{app.source.target}</Fact>}
        {app.target_namespace && <Fact label="Delivers to">{app.target_namespace}</Fact>}
      </div>

      {differ.length > 0 && (
        <Section title="Differs from Git" note={`${tool} sees these objects differently in the cluster than in the repository`}>
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
            {differ.map((r) => (
              <ResourceRow key={`${r.kind}/${r.namespace}/${r.name}`} cluster={cluster} resource={r} />
            ))}
          </ul>
          <Terminal commands={commandsFor(app)} />
          <p className="text-sm text-subtle">KubeiQ does not sync. The first command shows the difference, the second applies what Git says</p>
        </Section>
      )}

      <Section
        title="Objects"
        note={app.resources_cut ? "Not all of them: only your namespaces, or the first few hundred" : app.kind === "HelmRelease" ? "The workloads of the release. A HelmRelease does not list the rest" : undefined}
      >
        {rest.length > 0 ? (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
            {rest.map((r) => (
              <ResourceRow key={`${r.kind}/${r.namespace}/${r.name}`} cluster={cluster} resource={r} />
            ))}
          </ul>
        ) : (
          differ.length === 0 && <p className="text-sm text-muted">{tool} lists no objects for this app</p>
        )}
      </Section>

      {app.history.length > 0 && (
        <Section title="Deliveries">
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
            {app.history.map((d) => (
              <li key={`${d.revision}:${d.at}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 text-sm">
                <span className="font-mono text-[13px]" title={d.revision}>
                  {shortRevision(d.revision)}
                </span>
                <TimeAgo value={d.at} className="text-subtle" />
              </li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  );
}

/** One app beside the list: its state, where it comes from, what differs and what it delivers. */
export function GitOpsAppPanel({ cluster, namespace, name, onClose }: { cluster: string; namespace: string; name: string; onClose: () => void }) {
  const list = useApps(cluster, null);
  const data = list.data;
  const app = data?.apps.find((a) => a.namespace === namespace && keyOf(a) === name);
  const [kind, plain] = name.includes(":") ? name.split(":", 2) : ["", name];
  const error = list.error;
  return (
    <aside className="flex h-full flex-col">
      <div className="flex items-start gap-3 border-b border-border px-6 py-4">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <button type="button" onClick={onClose} className="self-start text-sm font-medium text-accent hover:underline xl:hidden">
            ← Back to GitOps
          </button>
          <h2 className="break-words font-semibold">{plain}</h2>
          <p className="text-sm text-subtle">
            {app ? `${TOOL_NAME[app.tool]} ${app.kind === "Application" ? "application" : app.kind}` : kind} in {namespace}
          </p>
        </div>
        <button type="button" onClick={onClose} aria-label="Close details" className="rounded p-1 text-subtle transition-colors hover:bg-surface-2 hover:text-fg">
          <CloseIcon width={18} height={18} />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {error && !data && <ErrorState title={`${plain} did not load`} error={error} onRetry={() => list.refetch()} />}
        {!data && !error && <SkeletonRows rows={8} className="p-6" />}
        {data && !app && <EmptyState title="This App Is Not Here" text="It was removed, or it delivers nothing to the namespaces you may read" />}
        {app && <Body cluster={cluster} app={app} />}
      </div>
    </aside>
  );
}
