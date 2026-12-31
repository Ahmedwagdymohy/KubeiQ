"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { ChevronDownIcon, ChevronIcon, SparkleIcon } from "@/components/icons";
import { objectHref, SEVERITIES, SeverityPill, targetLabel } from "@/components/security/shared";
import { control } from "@/components/settings/fields";
import { AnsweredBy } from "@/components/shared/answered-by";
import { ProductLink } from "@/components/shared/product-link";
import { ErrorState, SkeletonRows } from "@/components/states";
import { TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type RuntimeAlert, type SecuritySeverity } from "@/lib/api";

const URGENCY = { now: "Look now", soon: "Look soon", unclear: "Not clear from the alert" };

/** What Falco reported while things ran (Alert Intake delivers it). Events, not findings of a scan. */
export function RuntimeView({ cluster }: { cluster: string }) {
  const data = useQuery({ queryKey: ["security-runtime", cluster], queryFn: () => api.securityRuntime(cluster), refetchInterval: 30_000 });
  const me = useMe();
  const [min, setMin] = useState<SecuritySeverity>("low");
  const [open, setOpen] = useState<string | null>(null);
  if (data.isPending) return <SkeletonRows rows={5} />;
  if (data.error) return <ErrorState title="The runtime alerts did not load" error={data.error} onRetry={() => data.refetch()} />;
  const { alerts, connected } = data.data;
  const shown = alerts.filter((a) => SEVERITIES.indexOf(a.level) <= SEVERITIES.indexOf(min));

  if (alerts.length === 0)
    return (
      <section className="flex max-w-2xl flex-col gap-3 rounded-lg border border-border p-6 text-sm text-muted">
        <h2 className="text-lg font-semibold text-fg">{connected ? "No Runtime Alerts in the Last 7 Days" : "See What Happens Inside Running Containers"}</h2>
        {connected ? (
          <p>Falco is connected and reported nothing about the namespaces you can see. That is no proof that nothing happened: Falco reports what its rules describe</p>
        ) : (
          <>
            <p>
              Scans look at settings and images. Falco watches what containers do, for example a shell opened in a container or a password file being read. KubeiQ does
              not install Falco. If you run it, its alerts can come here
            </p>
            {me.data?.role === "admin" ? (
              <Link href="/settings#alerts" className="font-medium text-accent hover:underline">
                Add Falco in Alert Intake
              </Link>
            ) : (
              <p>Ask an admin to add Falco under Settings, Alert Intake</p>
            )}
          </>
        )}
      </section>
    );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <select
          aria-label="Lowest severity"
          value={min}
          onChange={(e) => setMin(e.target.value as SecuritySeverity)}
          className={control}
        >
          <option value="low">All severities</option>
          <option value="medium">Medium and above</option>
          <option value="high">High and above</option>
          <option value="critical">Critical only</option>
        </select>
        <p className="text-sm text-subtle">The last 7 days. These are things that happened, so they do not end by themselves and are not part of the score</p>
      </div>
      <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
        {shown.length === 0 && <li className="px-4 py-6 text-sm text-muted">Nothing matches this filter</li>}
        {shown.map((a) => (
          <li key={a.id} className="border-t border-border/70 first:border-t-0">
            <button
              type="button"
              aria-expanded={open === a.id}
              onClick={() => setOpen(open === a.id ? null : a.id)}
              className="grid w-full grid-cols-[16px_72px_minmax(0,1fr)] items-center gap-x-3 gap-y-0.5 px-4 py-2.5 text-left text-sm hover:bg-surface md:grid-cols-[16px_72px_minmax(0,1fr)_minmax(0,0.8fr)_150px]"
            >
              {open === a.id ? <ChevronDownIcon className="text-subtle" /> : <ChevronIcon className="text-subtle" />}
              <SeverityPill severity={a.level} />
              <span className="truncate font-medium">{a.title}</span>
              <span className="col-start-3 truncate text-muted md:col-start-auto">{about(a)}</span>
              <span className="col-start-3 text-xs text-subtle md:col-start-auto md:text-right">
                <TimeAgo value={a.last_seen} />
                {a.count > 1 && ` · ${a.count} times`}
              </span>
            </button>
            {open === a.id && <Details cluster={cluster} alert={a} />}
          </li>
        ))}
      </ul>
    </div>
  );
}

function about(a: RuntimeAlert): string {
  if (a.workload) return `${a.workload.kind} ${targetLabel(a.workload)}`;
  if (a.namespace) return a.namespace;
  return a.facts.node ? `Node ${a.facts.node}` : "A node";
}

const FACTS: [string, string][] = [
  ["container", "Container"],
  ["image", "Image"],
  ["process", "Process"],
  ["user", "User"],
  ["node", "Node"],
  ["tags", "Tags"],
];

function Details({ cluster, alert: a }: { cluster: string; alert: RuntimeAlert }) {
  const href = a.workload && objectHref(cluster, a.workload);
  return (
    <div className="flex flex-col gap-4 border-t border-border/70 bg-surface/50 px-4 py-4 text-sm">
      {(a.triage || a.asking) && (
        <section className="flex flex-col gap-1.5">
          <h3 className="flex items-center gap-1.5 font-semibold">
            <SparkleIcon width={14} height={14} className="text-accent" /> What this may mean
          </h3>
          {!a.triage ? (
            <p className="text-muted">Asking the AI model</p>
          ) : a.triage.error ? (
            <p className="text-subtle">There is no AI answer: {a.triage.error}</p>
          ) : (
            <>
              {a.triage.urgency && <p className={`font-medium ${a.triage.urgency === "now" ? "text-danger" : "text-fg"}`}>{URGENCY[a.triage.urgency]}</p>}
              <p className="text-muted">{a.triage.meaning}</p>
              {a.triage.check.length > 0 && (
                <ul className="ml-4 list-disc space-y-0.5 text-muted">
                  {a.triage.check.map((c) => (
                    <li key={c}>{c}</li>
                  ))}
                </ul>
              )}
              <p className="text-xs text-subtle">Written by AI from this alert alone. It cannot tell you that an alert is harmless</p>
              <AnsweredBy answer={a.triage} />
            </>
          )}
        </section>
      )}
      <section className="flex flex-col gap-2">
        <h3 className="font-semibold">What Falco said</h3>
        <ul className="flex flex-col gap-2">
          {a.events.map((e, i) => (
            <li key={i} className="flex flex-col gap-0.5">
              <span className="text-xs text-subtle">
                <TimeAgo value={e.at} />
                {i === 0 && a.events.length > 1 && " · the first one"}
              </span>
              <span className="whitespace-pre-wrap break-words font-mono text-xs leading-5 text-muted">{e.text || "Nothing beyond the rule's name"}</span>
            </li>
          ))}
        </ul>
        <p className="text-xs text-subtle">Whoever ran the process chose its command line. Do not run or open what it says</p>
      </section>
      <dl className="grid grid-cols-[88px_minmax(0,1fr)] gap-x-3 gap-y-1 text-[13px]">
        <dt className="text-subtle">Priority</dt>
        <dd className="capitalize">{a.priority}</dd>
        {a.pod && (
          <>
            <dt className="text-subtle">Pod</dt>
            <dd className="break-all">{a.pod}</dd>
          </>
        )}
        {FACTS.filter(([key]) => a.facts[key]).map(([key, label]) => (
          <div key={key} className="contents">
            <dt className="text-subtle">{label}</dt>
            <dd className="wrap-anywhere">{a.facts[key]}</dd>
          </div>
        ))}
        <dt className="text-subtle">First seen</dt>
        <dd>
          <TimeAgo value={a.first_seen} />
        </dd>
        <dt className="text-subtle">Source</dt>
        <dd>{a.source}</dd>
      </dl>
      {href && (
        <ProductLink href={href} className="flex h-8 w-fit items-center rounded-lg border border-control px-3 font-medium hover:bg-surface">
          Open in Cluster Manager
        </ProductLink>
      )}
    </div>
  );
}
