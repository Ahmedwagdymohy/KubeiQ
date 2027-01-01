"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type ReactNode } from "react";

import { control } from "@/components/settings/fields";
import { useScopedClusters } from "@/components/shell/status-bar";
import { EmptyState, ErrorState, Skeleton, SkeletonRows } from "@/components/states";
import { RefreshIcon } from "@/components/icons";
import { Command, CommandBar, Dot, PageHeader, PreviewNote, Terminal } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type UpgradeLevel, type UpgradeReport } from "@/lib/api";

const TONE: Record<UpgradeLevel, string> = { blocker: "critical", warning: "warning", info: "info", ok: "healthy" };
const WORD: Record<UpgradeLevel, string> = { blocker: "Blocks the upgrade", warning: "Needs a look", info: "For you to check", ok: "Fine" };
const TEXT: Record<UpgradeLevel, string> = { blocker: "text-danger", warning: "text-warning", info: "text-muted", ok: "text-healthy" };

function Level({ level }: { level: UpgradeLevel }) {
  return (
    <span className={`inline-flex shrink-0 items-center gap-2 text-sm font-medium ${TEXT[level]}`}>
      <Dot tone={TONE[level]} label={WORD[level]} />
      {WORD[level]}
    </span>
  );
}

function Section({ title, count, children }: { title: string; count?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
        <h2 className="text-base font-semibold">{title}</h2>
        {count && <span className="text-sm text-subtle">{count}</span>}
      </div>
      {children}
    </section>
  );
}

const list = "flex flex-col divide-y divide-border rounded-lg border border-border bg-surface";
const quiet = "rounded-lg border border-border bg-surface px-4 py-3 text-sm text-muted";

/**
 * What stands between a cluster and its next Kubernetes version: objects written with API
 * versions that are going away, old API calls the API server still counts, add-ons, node
 * versions, and what staying behind costs on a managed service. Read-only.
 */
export function UpgradeAdvisor() {
  const { current, clusters } = useScopedClusters();
  const admin = useMe().data?.role === "admin";
  const cluster = current?.id ?? null;
  const [target, setTarget] = useState<string | null>(null);
  const report = useQuery({
    queryKey: ["upgrades", cluster, target],
    queryFn: () => api.upgradeReport(cluster!, target),
    enabled: Boolean(cluster),
    staleTime: 60_000,
  });
  const r = report.data;

  return (
    <div className="flex flex-col gap-8 p-4 sm:p-6">
      <div className="flex flex-col gap-1">
        <PageHeader title="Upgrades" subline="What stands between this cluster and its next Kubernetes version" />
        <PreviewNote untried="on GKE, EKS or AKS" />
      </div>
      {r && (
        <CommandBar>
          <label className="mr-2 flex items-center gap-2 px-2 text-sm text-muted">
            Upgrade to
            <select
              value={r.target}
              onChange={(e) => setTarget(e.target.value)}
              className={`${control} tabular-nums`}
            >
              {r.targets.map((t) => (
                <option key={t} value={t}>
                  Kubernetes {t}
                </option>
              ))}
            </select>
          </label>
          <Command icon={<RefreshIcon className={report.isFetching ? "animate-spin [animation-duration:1.2s]" : ""} />} onClick={() => void report.refetch()}>
            Check Again
          </Command>
        </CommandBar>
      )}

      {!cluster ? (
        clusters.isPending ? (
          <SkeletonRows rows={6} />
        ) : clusters.isError ? (
          <ErrorState title="The clusters did not load" error={clusters.error} onRetry={() => clusters.refetch()} />
        ) : (
          <EmptyState
            title="No Cluster to Check"
            text={admin ? "Connect a cluster to see what its next upgrade needs" : "Ask an admin to add a cluster to one of your projects"}
            action={
              admin && (
                <Link href="/settings#clusters" className="inline-flex h-9 items-center rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink hover:bg-accent-strong">
                  Connect a Cluster
                </Link>
              )
            }
          />
        )
      ) : !r ? (
        report.isError ? (
          <ErrorState title="The upgrade check did not finish" error={report.error} onRetry={() => report.refetch()} />
        ) : (
          <div className="flex flex-col gap-6">
            <Skeleton className="h-20 w-full rounded-lg" />
            <SkeletonRows rows={8} />
          </div>
        )
      ) : (
        <Report report={r} stale={report.isFetching} />
      )}
    </div>
  );
}

function Report({ report: r, stale }: { report: UpgradeReport; stale: boolean }) {
  const blockers =
    r.apis.filter((f) => f.level === "blocker").length +
    r.api_calls.filter((f) => f.level === "blocker").length +
    r.addons.filter((f) => f.level === "blocker").length +
    r.nodes.filter((f) => f.level === "blocker").length;
  const verdict =
    blockers > 0
      ? `${blockers} ${blockers === 1 ? "thing blocks" : "things block"} the upgrade to Kubernetes ${r.target}`
      : r.unknown.length > 0
        ? `Nothing found that blocks Kubernetes ${r.target}, but ${r.unknown.length} ${r.unknown.length === 1 ? "check" : "checks"} could not run`
        : `Nothing found that blocks the upgrade to Kubernetes ${r.target}`;
  return (
    <div className={`flex flex-col gap-8 transition-opacity ${stale ? "opacity-60" : ""}`}>
      <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface px-5 py-4">
        <div className="flex items-center gap-2.5">
          <Dot tone={blockers ? "critical" : r.unknown.length ? "warning" : "healthy"} />
          <p className="text-base font-semibold">{verdict}</p>
        </div>
        <p className="text-sm text-muted">
          This cluster runs <span className="font-mono text-[13px]">{r.current_full}</span>. Control planes move one minor version at a time
        </p>
      </div>

      <Section title="Objects Written With Old API Versions" count={r.apis.length ? `${r.apis.length} of ${r.scanned_objects} checked` : undefined}>
        {r.apis.length === 0 ? (
          <p className={quiet}>
            {r.scanned_objects === 0
              ? "No objects were read, so this says nothing about them. See Not Checked"
              : `None of ${r.scanned_objects} objects was written with an API version removed up to Kubernetes ${r.apis_cover}`}
          </p>
        ) : (
          <ul className={list}>
            {r.apis.map((f) => (
              <li key={`${f.kind}/${f.namespace}/${f.name}`} className="flex flex-col gap-2 px-4 py-3">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <span className="min-w-0 break-all font-mono text-[13px] font-medium">
                    {f.kind}/{f.namespace ? `${f.namespace}/` : ""}
                    {f.name}
                  </span>
                  <span className="text-sm text-muted">
                    <span className="font-mono text-[13px]">{f.api_version}</span>, removed in {f.removed_in}
                  </span>
                  <span className="ml-auto">
                    <Level level={f.level} />
                  </span>
                </div>
                <p className="text-sm text-muted">{f.advice}</p>
                {f.command && <Terminal commands={[f.command]} />}
              </li>
            ))}
          </ul>
        )}
        {r.truncated && <p className="text-[13px] text-subtle">The list is cut after the most urgent ones. Fix these and check again to see the rest</p>}
      </Section>

      {r.api_calls.length > 0 && (
        <Section title="Old API Versions Still Being Called" count="Seen by the API server since it started">
          <ul className={list}>
            {r.api_calls.map((c) => (
              <li key={`${c.api_version}/${c.resource}`} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 px-4 py-3">
                <span className="font-mono text-[13px] font-medium">
                  {c.resource}.{c.api_version}
                </span>
                <span className="text-sm text-muted">
                  {c.removed_in ? `Removed in ${c.removed_in}` : "Deprecated, no removal announced"}
                  {c.replacement ? `. Use ${c.replacement}` : ""}
                </span>
                <span className="ml-auto">
                  <Level level={c.level} />
                </span>
              </li>
            ))}
          </ul>
          <p className="text-[13px] text-subtle">
            A client asked for these: a controller, a pipeline or a script. The API server&apos;s audit log names which one
          </p>
        </Section>
      )}

      <Section title="Add-ons" count={r.addons.length ? `${r.addons.length} found` : undefined}>
        {r.addons.length === 0 ? (
          <p className={quiet}>No add-on KubeiQ knows was found in this cluster</p>
        ) : (
          <ul className={list}>
            {r.addons.map((a) => (
              <li key={a.id} className="flex flex-col gap-1.5 px-4 py-3">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <span className="text-sm font-medium">{a.name}</span>
                  {a.version && <span className="text-sm tabular-nums text-muted">{a.version}</span>}
                  <span className="ml-auto">
                    <Level level={a.level} />
                  </span>
                </div>
                <p className="text-sm text-muted">{a.summary}</p>
                <p className="text-[13px] text-subtle">
                  <span className="font-mono">{a.where}</span>
                  {a.link && (
                    <>
                      {" · "}
                      <a href={a.link} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                        Where this is written
                      </a>
                    </>
                  )}
                </p>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Nodes">
        {r.nodes.length === 0 ? (
          <p className={quiet}>No node versions to show</p>
        ) : (
          <ul className={list}>
            {r.nodes.map((n, i) => (
              <li key={i} className="flex flex-col gap-1.5 px-4 py-3">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <span className="text-sm font-medium">
                    {n.count} {n.count === 1 ? "node" : "nodes"}
                  </span>
                  <span className="ml-auto">
                    <Level level={n.level} />
                  </span>
                </div>
                <p className="text-sm text-muted">{n.summary}</p>
                {n.nodes.length > 0 && (
                  <p className="break-all font-mono text-[13px] text-subtle">
                    {n.nodes.join(", ")}
                    {n.count > n.nodes.length ? ` and ${n.count - n.nodes.length} more` : ""}
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Support" count={r.support.provider ?? undefined}>
        <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface px-4 py-3">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <p className="min-w-0 flex-1 text-sm">{r.support.summary}</p>
            {r.support.level !== "info" && <Level level={r.support.level} />}
          </div>
          {(r.support.link || r.support.as_of) && (
            <p className="text-[13px] text-subtle">
              {r.support.as_of && `Dates and prices as of ${r.support.as_of}. They change, so check your provider. `}
              {r.support.link && (
                <a href={r.support.link} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                  {r.support.provider ? "The provider’s calendar" : "Kubernetes releases"}
                </a>
              )}
            </p>
          )}
        </div>
      </Section>

      {r.unknown.length > 0 && (
        <Section title="Not Checked">
          <ul className={list}>
            {r.unknown.map((u) => (
              <li key={u.what} className="flex flex-col gap-1 px-4 py-3">
                <span className="text-sm font-medium">{u.what}</span>
                <span className="text-sm text-muted">{u.why}</span>
              </li>
            ))}
          </ul>
        </Section>
      )}

      <p className="text-[13px] text-subtle">
        KubeiQ&apos;s list of removed APIs follows the{" "}
        <a href={r.apis_source} target="_blank" rel="noreferrer" className="text-accent hover:underline">
          Kubernetes deprecation guide
        </a>{" "}
        as of {r.data_checked} and covers Kubernetes up to {r.apis_cover}. Read the guide for anything newer. KubeiQ reads object metadata only, and changes nothing
      </p>
    </div>
  );
}
