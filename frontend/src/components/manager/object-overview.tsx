import Link from "next/link";

import { StatusPill } from "@/components/manager/columns";
import { CuratedOverview } from "@/components/manager/curated-overview";
import { age } from "@/components/manager/kinds";
import { useRollouts } from "@/components/manager/rollouts";
import { ManagedByLine, useGitOpsOwner } from "@/components/shared/managed-by";
import { hasPlaceholder, Terminal, TimeAgo } from "@/components/ui";
import type { KindInfo, KubeObject, PortForward } from "@/lib/api";
import { releaseHref } from "@/lib/helm";
import { VERDICT } from "@/lib/rollouts";

type Condition = { type: string; status: string; reason?: string; message?: string };
type Container = { name: string; image?: string };
type ContainerStatus = {
  name: string;
  ready?: boolean;
  restartCount?: number;
  state?: Record<string, { reason?: string }>;
};

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[140px_minmax(0,1fr)] gap-4 py-2 text-sm">
      <span className="text-subtle">{label}</span>
      <span className="min-w-0 break-words">{children}</span>
    </div>
  );
}

function Block({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-medium text-muted">{title}</h3>
      {children}
    </section>
  );
}

function containersOf(obj: KubeObject["object"]): Container[] {
  const spec = obj.spec as
    | { containers?: Container[]; template?: { spec?: { containers?: Container[] } } }
    | undefined;
  const cronJob = obj.spec as
    | { jobTemplate?: { spec?: { template?: { spec?: { containers?: Container[] } } } } }
    | undefined;
  return (
    spec?.containers ??
    spec?.template?.spec?.containers ??
    cronJob?.jobTemplate?.spec?.template?.spec?.containers ??
    []
  );
}

/** Why an object's content is not shown: Secrets, and the releases Helm keeps in ConfigMaps. */
export function hiddenText(kind: KindInfo): string {
  return kind.kind === "Secret"
    ? "Secret values are never read. Only names and metadata are shown."
    : "Helm keeps a release here, and it can contain secret values, so it is not read. Only names and metadata are shown.";
}

/** Commands to reach the object's ports from the reader's own computer. KubeiQ forwards nothing. */
function Forward({ forward }: { forward: PortForward }) {
  const { ports, note } = forward;
  const named = ports.filter((p) => p.port !== null);
  return (
    <Block title="Port-Forward">
      {ports.length > 0 && (
        <>
          <p className="text-sm text-subtle">Opens {ports.length === 1 ? "the port" : "a port"} on your computer while the command runs, with your own access to the cluster</p>
          <Terminal commands={ports.map((p) => p.command)} />
        </>
      )}
      {named.length > 0 && (
        <p className="break-words text-sm text-muted">
          Then open{" "}
          {named.map((p, i) => (
            <span key={p.port}>
              {i > 0 && ", "}
              <code className="font-mono text-[13px]">localhost:{p.local}</code>
              {(named.length > 1 || p.name) && ` for ${p.name ?? p.port}`}
            </span>
          ))}
        </p>
      )}
      {note && <p className="text-sm text-muted">{note}</p>}
      {ports.some((p) => hasPlaceholder(p.command)) && <p className="text-sm text-subtle">Replace the highlighted value</p>}
    </Block>
  );
}

export function ObjectOverview({ cluster, detail, kind }: { cluster: string; detail: KubeObject; kind: KindInfo }) {
  const obj = detail.object;
  const meta = obj.metadata ?? {};
  const status = (obj.status ?? {}) as {
    conditions?: Condition[];
    phase?: string;
    replicas?: number;
    readyReplicas?: number;
    containerStatuses?: ContainerStatus[];
    podIP?: string;
  };
  const spec = (obj.spec ?? {}) as { replicas?: number; nodeName?: string; type?: string };
  const release = meta.annotations?.["meta.helm.sh/release-name"];
  const releaseNamespace = meta.annotations?.["meta.helm.sh/release-namespace"];
  const labels = Object.entries(meta.labels ?? {});
  const containers = containersOf(obj);
  const statuses = new Map((status.containerStatuses ?? []).map((s) => [s.name, s]));
  const owner = useGitOpsOwner(cluster, kind.kind, meta.namespace ?? null, meta.name ?? "", Boolean(meta.name));
  const rolledOut = ["Deployment", "StatefulSet", "DaemonSet"].includes(kind.kind) && Boolean(meta.namespace && meta.name);
  const lastRollout = useRollouts(cluster, meta.namespace ?? null, `${kind.kind}/${meta.namespace}/${meta.name}`, rolledOut).data?.[0];

  return (
    <div className="flex flex-col gap-6 p-6">
      {detail.curated && <CuratedOverview cluster={cluster} view={detail.curated} />}
      <div className="flex flex-col divide-y divide-border">
        {meta.namespace && <Row label="Namespace">{meta.namespace}</Row>}
        <Row label="Created">
          {meta.creationTimestamp
            ? `${new Date(meta.creationTimestamp).toLocaleString()} (${age(meta.creationTimestamp)} ago)`
            : "Unknown"}
        </Row>
        {status.phase && <Row label="Phase">{status.phase}</Row>}
        {spec.replicas !== undefined && (
          <Row label="Replicas">
            {status.readyReplicas ?? 0} of {spec.replicas} ready
          </Row>
        )}
        {spec.nodeName && <Row label="Node">{spec.nodeName}</Row>}
        {status.podIP && <Row label="Pod IP">{status.podIP}</Row>}
        {kind.kind === "Service" && spec.type && <Row label="Type">{spec.type}</Row>}
        {meta.ownerReferences?.length ? (
          <Row label="Owned by">
            {meta.ownerReferences.map((o) => `${o.kind} ${o.name}`).join(", ")}
          </Row>
        ) : null}
        {release && releaseNamespace && (
          <Row label="Helm release">
            <Link href={releaseHref(cluster, releaseNamespace, release)} className="text-accent hover:underline">
              {release}
            </Link>
          </Row>
        )}
        {owner.data && (
          <Row label="Delivered by">
            <ManagedByLine cluster={cluster} owner={owner.data} />
          </Row>
        )}
        {lastRollout && (
          <Row label="Last rollout">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <StatusPill text={VERDICT[lastRollout.verdict].label} tone={VERDICT[lastRollout.verdict].tone} />
              <span className="text-muted">
                <TimeAgo value={lastRollout.at} />
              </span>
              <span className="min-w-0 break-words text-muted">{lastRollout.detail ?? lastRollout.title}</span>
            </span>
          </Row>
        )}
      </div>

      {detail.values_hidden && <p className="text-sm text-muted">{hiddenText(kind)}</p>}

      {containers.length > 0 && (
        <Block title="Containers">
          <div className="flex flex-col divide-y divide-border rounded-md border border-border">
            {containers.map((c) => {
              const s = statuses.get(c.name);
              const waiting = s?.state ? Object.values(s.state)[0]?.reason : undefined;
              return (
                <div key={c.name} className="flex flex-col gap-0.5 px-4 py-2.5 text-sm">
                  <span className="flex items-center justify-between gap-3">
                    <span className="font-medium">{c.name}</span>
                    {s && (
                      <span className={s.ready ? "text-healthy" : "text-danger"}>
                        {s.ready ? "Ready" : (waiting ?? "Not ready")}
                        {s.restartCount ? ` · ${s.restartCount} restarts` : ""}
                      </span>
                    )}
                  </span>
                  {c.image && <code className="break-all font-mono text-xs text-muted">{c.image}</code>}
                </div>
              );
            })}
          </div>
        </Block>
      )}

      {detail.port_forward && <Forward forward={detail.port_forward} />}

      {status.conditions?.length && !detail.curated?.conditions.length ? (
        <Block title="Conditions">
          <div className="flex flex-col divide-y divide-border rounded-md border border-border">
            {status.conditions.map((c) => (
              <div key={c.type} className="flex flex-col gap-0.5 px-4 py-2.5 text-sm">
                <span className="flex items-center justify-between gap-3">
                  <span>{c.type}</span>
                  <span className={c.status === "True" ? "text-healthy" : "text-muted"}>
                    {c.status === "True" ? "Yes" : c.status === "False" ? "No" : c.status}
                  </span>
                </span>
                {c.message && <span className="text-xs text-subtle">{c.message}</span>}
              </div>
            ))}
          </div>
        </Block>
      ) : null}

      {labels.length > 0 && (
        <Block title="Labels">
          <div className="flex flex-wrap gap-1.5">
            {labels.map(([k, v]) => (
              <code
                key={k}
                className="rounded border border-border bg-surface px-2 py-0.5 font-mono text-xs text-muted"
              >
                {k}={v}
              </code>
            ))}
          </div>
        </Block>
      )}
    </div>
  );
}
