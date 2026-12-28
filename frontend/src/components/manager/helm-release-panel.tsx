"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type ReactNode } from "react";

import { CloseIcon } from "@/components/icons";
import { StatusPill } from "@/components/manager/columns";
import { RecordsNotice } from "@/components/manager/helm-releases";
import { KindIcon } from "@/components/manager/kind-icons";
import { ErrorState, SkeletonRows } from "@/components/states";
import { Dot, hasPlaceholder, Terminal, TimeAgo } from "@/components/ui";
import { useClusterHealth } from "@/hooks/use-cluster-health";
import { api, type HelmObject, type HelmReleaseDetail, type HelmRevision, type WorkloadHealth } from "@/lib/api";
import { chartText, helmStatus, objectHealth, objectHref, releaseStatus } from "@/lib/helm";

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

function AdviceBox({ release }: { release: HelmReleaseDetail }) {
  const { advice } = release;
  if (!advice) return null;
  const critical = advice.tone === "critical";
  return (
    <div className={`flex flex-col gap-2.5 rounded-lg border p-4 text-sm ${critical ? "border-danger/40 bg-danger-soft" : "border-border bg-surface"}`}>
      <p className="flex items-center gap-2 font-medium">
        <Dot tone={advice.tone} />
        {advice.title}
      </p>
      <p className="text-muted">{advice.text}</p>
      {advice.commands.length > 0 && <Terminal commands={advice.commands} />}
      {advice.commands.some(hasPlaceholder) && <p className="text-subtle">Replace the highlighted values</p>}
    </div>
  );
}

const WORDS = { failing: "Failing", degraded: "Degraded", healthy: "Healthy", unknown: "Health unknown" } as const;
const TONES = { failing: "critical", degraded: "warning", healthy: "healthy", unknown: "info" } as const;

function ObjectRow({ cluster, object, home, health }: { cluster: string; object: HelmObject; home: string; health: WorkloadHealth | undefined }) {
  const state = objectHealth(object, health);
  const elsewhere = object.namespace !== home;
  return (
    <li className="flex items-start gap-3 px-4 py-2.5 text-sm">
      <KindIcon resource={object.resource} className="mt-0.5 shrink-0 text-subtle" />
      <div className="flex min-w-0 flex-1 flex-col">
        <Link href={objectHref(cluster, object)} className="break-all font-medium hover:underline">
          {object.name}
        </Link>
        <span className="break-words text-subtle">
          {object.kind}
          {elsewhere && (object.namespace ? ` in ${object.namespace}` : ", cluster-wide")}
        </span>
        {state?.reason && <span className="break-words text-muted">{state.reason}</span>}
      </div>
      {state && (
        <span className="flex shrink-0 items-center gap-2 text-muted">
          <Dot tone={TONES[state.state]} label="" />
          {WORDS[state.state]}
        </span>
      )}
    </li>
  );
}

function RevisionRow({ revision }: { revision: HelmRevision }) {
  const [open, setOpen] = useState(false);
  const status = helmStatus(revision.status);
  return (
    <li className="flex flex-col gap-2.5 px-4 py-2.5 text-sm">
      <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="w-8 font-medium tabular-nums">{revision.revision}</span>
        <StatusPill text={status.label} tone={status.tone} />
        <TimeAgo value={revision.created} className="text-subtle" />
        {revision.rollback && (
          <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="ml-auto text-accent hover:underline">
            Go Back to This
          </button>
        )}
      </span>
      {open && revision.rollback && <Terminal commands={[revision.rollback]} />}
    </li>
  );
}

function Body({ cluster, release }: { cluster: string; release: HelmReleaseDetail }) {
  // The same answer as the status bar and Overview, already in memory.
  const health = useClusterHealth(cluster, null);
  const status = releaseStatus(release);
  const advised = new Set(release.advice?.commands);
  const commands = release.commands.filter((c) => !advised.has(c.command));
  const known = release.source === "record";
  return (
    <div className="flex flex-col gap-6 p-6">
      <AdviceBox release={release} />
      {!known && release.records !== "read" && <RecordsNotice records={release.records} namespace={release.namespace} />}
      {!known && release.records === "read" && (
        <p className="rounded-lg border border-border bg-surface p-4 text-sm text-muted">
          Helm has no record of this release here, only objects that name it. It may have been uninstalled with some objects kept, or Helm keeps its records in a database
        </p>
      )}
      <div className="flex flex-col divide-y divide-border">
        <Fact label="Status">{known ? <StatusPill text={status.label} tone={status.tone} /> : "Unknown"}</Fact>
        <Fact label="Chart">
          {chartText(release) || "Unknown. No object of this release has a helm.sh/chart label"}
          {release.charts.length > 1 && <span className="text-subtle"> (with the charts it depends on)</span>}
        </Fact>
        {known && (
          <>
            <Fact label="Revision">{release.revision}</Fact>
            <Fact label="Last change">
              <TimeAgo value={release.changed} />
            </Fact>
          </>
        )}
        {release.storage === "configmaps" && <Fact label="Records">In ConfigMaps, so Helm needs HELM_DRIVER=configmap</Fact>}
      </div>

      <Section title="Objects" note={release.limited ? "Only what is in your namespaces" : undefined}>
        {release.objects.length > 0 ? (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
            {release.objects.map((o) => (
              <ObjectRow key={`${o.kind}/${o.namespace}/${o.name}`} cluster={cluster} object={o} home={release.namespace} health={health.data} />
            ))}
            {release.more_objects > 0 && <li className="px-4 py-2.5 text-sm text-subtle">and {release.more_objects} more</li>}
          </ul>
        ) : (
          <p className="text-sm text-muted">No object here names this release</p>
        )}
        {release.unchecked.length > 0 && <p className="text-sm text-warning">Could not look for: {release.unchecked.join(", ")}</p>}
        {release.cut.map((text) => (
          <p key={text} className="text-sm text-warning">
            {text}
          </p>
        ))}
        <p className="text-sm text-subtle">Custom resources and hooks of a chart are not listed</p>
      </Section>

      {release.history.length > 0 && (
        <Section title="Revisions">
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
            {release.history.map((r) => (
              <RevisionRow key={r.revision} revision={r} />
            ))}
            {release.more_revisions > 0 && <li className="px-4 py-2.5 text-sm text-subtle">and {release.more_revisions} older</li>}
          </ul>
        </Section>
      )}

      {commands.length > 0 && (
        <Section title="Commands" note="KubeiQ does not run Helm. Run these yourself, with your own access. The values can contain secrets">
          <Terminal commands={commands.map((c) => c.command)} />
          {commands.some((c) => hasPlaceholder(c.command)) && <p className="text-sm text-subtle">The first command lists the revisions to choose from</p>}
        </Section>
      )}
    </div>
  );
}

/** One release beside the list: what is wrong with it, its objects, its revisions and commands. */
export function HelmReleasePanel({ cluster, namespace, name, onClose }: { cluster: string; namespace: string; name: string; onClose: () => void }) {
  const release = useQuery({
    queryKey: ["manager", "helm", cluster, namespace, name],
    queryFn: () => api.helmRelease(cluster, namespace, name),
    refetchInterval: 30_000,
  });
  return (
    <aside className="flex h-full flex-col">
      <div className="flex items-start gap-3 border-b border-border px-6 py-4">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <button type="button" onClick={onClose} className="self-start text-sm font-medium text-accent hover:underline xl:hidden">
            ← Back to Helm Releases
          </button>
          <h2 className="break-words font-semibold">{name}</h2>
          <p className="text-sm text-subtle">Helm release in {namespace}</p>
        </div>
        <button type="button" onClick={onClose} aria-label="Close details" className="rounded p-1 text-subtle transition-colors hover:bg-surface-2 hover:text-fg">
          <CloseIcon width={18} height={18} />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {release.error && !release.data && <ErrorState title={`${name} did not load`} error={release.error} onRetry={() => release.refetch()} />}
        {release.isPending && <SkeletonRows rows={8} className="p-6" />}
        {release.data && <Body cluster={cluster} release={release.data} />}
      </div>
    </aside>
  );
}
