"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

import { ApplyFix } from "@/components/doctor/apply-fix";
import { FixPullRequest } from "@/components/doctor/fix-pull-request";
import { Evidence } from "@/components/doctor/evidence";
import { Proposals } from "@/components/doctor/proposals";
import { ShareReport } from "@/components/doctor/report";
import { managerHref, mapHref, parseRef } from "@/components/doctor/resource-links";
import { ProductLink } from "@/components/shared/product-link";
import { TeamRunbooks } from "@/components/doctor/team-runbooks";
import { SeenBefore } from "@/components/shared/seen-before";
import { AnsweredBy } from "@/components/shared/answered-by";
import { ManagedByNote } from "@/components/shared/managed-by";
import { WhatChanged } from "@/components/shared/what-changed";
import { ChevronIcon, SparkleIcon } from "@/components/icons";
import { Dot, hasPlaceholder, RichText, Terminal } from "@/components/ui";
import type { Diagnosis, Recall, RunbookShown, Severity } from "@/lib/api";

/** Severity as a word beside the dot, so it never rests on colour alone. */
const SEVERITY: Record<Severity, { label: string; className: string }> = {
  critical: { label: "Critical", className: "text-danger" },
  warning: { label: "Warning", className: "text-warning" },
  info: { label: "Info", className: "text-muted" },
};

/** The incident a resource belongs to: its own workload, or one it affects. */
function matches(diagnosis: Diagnosis, ref: string): boolean {
  return diagnosis.workload === ref || diagnosis.affected.includes(ref);
}

/** The incident shown first: the focused resource's, else the first (most severe). */
export function initialIncident(diagnoses: Diagnosis[], focus: string | null): string | null {
  const focused = focus ? diagnoses.find((d) => matches(d, focus)) : undefined;
  return (focused ?? diagnoses[0])?.incident_id ?? null;
}

export function IncidentList({
  investigationId,
  diagnoses,
  memory,
  runbooks = {},
  clusterId,
  focus = null,
  onOpen,
  onAsk,
}: {
  investigationId: string;
  diagnoses: Diagnosis[];
  /** Earlier times of the same problems, by incident. */
  memory: Record<string, Recall>;
  /** The team's runbooks that fit, by incident. */
  runbooks?: Record<string, RunbookShown[]>;
  /** The cluster that was scanned; Affected Resources link to it in Cluster Manager and the Map. */
  clusterId: string;
  focus?: string | null;
  onOpen?: (incidentId: string) => void;
  onAsk?: (incidentId: string) => void;
}) {
  const focused = focus ? diagnoses.find((d) => matches(d, focus)) : undefined;
  const [open, setOpen] = useState<string | null>(initialIncident(diagnoses, focus));
  return (
    <ul className="flex flex-col gap-px">
      {diagnoses.map((diagnosis) => (
        <IncidentRow
          key={diagnosis.incident_id}
          investigationId={investigationId}
          diagnosis={diagnosis}
          memory={memory[diagnosis.incident_id]}
          runbooks={runbooks[diagnosis.incident_id]}
          clusterId={clusterId}
          focused={diagnosis === focused}
          expanded={open === diagnosis.incident_id}
          onToggle={() => {
            const opening = open !== diagnosis.incident_id;
            setOpen(opening ? diagnosis.incident_id : null);
            if (opening) onOpen?.(diagnosis.incident_id);
          }}
          onAsk={onAsk && (() => onAsk(diagnosis.incident_id))}
        />
      ))}
    </ul>
  );
}

function IncidentRow({
  investigationId,
  diagnosis,
  memory,
  runbooks,
  clusterId,
  focused,
  expanded,
  onToggle,
  onAsk,
}: {
  investigationId: string;
  diagnosis: Diagnosis;
  memory?: Recall;
  runbooks?: RunbookShown[];
  clusterId: string;
  focused: boolean;
  expanded: boolean;
  onToggle: () => void;
  onAsk?: () => void;
}) {
  const { kind, namespace, name } = parseRef(diagnosis.workload);
  const severity = SEVERITY[diagnosis.severity] ?? SEVERITY.info;
  const row = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (!focused) return;
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    row.current?.scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
  }, [focused]);
  return (
    <li
      ref={row}
      className={`scroll-mt-4 bg-bg ${focused ? "shadow-[inset_2px_0_0_var(--accent)]" : ""}`}
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="flex w-full items-start gap-4 px-6 py-5 text-left transition-colors hover:bg-surface sm:px-8"
      >
        <span className="pt-2">
          <Dot tone={diagnosis.severity} />
        </span>
        <span className="flex min-w-0 flex-1 flex-col gap-1">
          <span className="flex flex-wrap items-baseline gap-x-2">
            <span className={`text-xs font-semibold ${severity.className}`}>{severity.label}</span>
            <span className="font-semibold text-fg">{name}</span>
            <span className="font-mono text-xs text-subtle">
              {kind}
              {namespace ? `/${namespace}` : ""}
            </span>
          </span>
          <span className={`text-fg/90 ${expanded ? "" : "line-clamp-2"}`}>
            <RichText text={diagnosis.root_cause} />
          </span>
        </span>
        <span className="flex shrink-0 items-center gap-3 pt-0.5">
          <span className="text-sm tabular-nums text-muted" title="Confidence">
            {diagnosis.confidence}%
          </span>
          <ChevronIcon
            className={`text-subtle transition-transform ${expanded ? "rotate-90" : ""}`}
          />
        </span>
      </button>

      {expanded && (
        <div className="flex flex-col gap-6 px-6 pb-8 pl-[3.25rem] sm:px-8 sm:pl-[3.75rem]">
          <SeenBefore memory={memory} />
          <TeamRunbooks runbooks={runbooks} cluster={clusterId} />

          {diagnosis.fix_steps.length > 0 && (
            <Block title="How to Fix">
              <ol className="flex list-decimal flex-col gap-1.5 pl-5 text-fg/90">
                {diagnosis.fix_steps.map((step) => (
                  <li key={step}>
                    <RichText text={step} />
                  </li>
                ))}
              </ol>
            </Block>
          )}

          {diagnosis.commands.length > 0 && (
            <div className="flex flex-col gap-2">
              <Terminal commands={diagnosis.commands} />
              {diagnosis.commands.some(hasPlaceholder) && (
                <p className="text-sm text-muted">
                  Replace the <span className="text-warning">highlighted</span> values before
                  running.
                </p>
              )}
            </div>
          )}

          <ManagedByNote cluster={clusterId} owner={diagnosis.managed_by} workload={diagnosis.workload} />

          {diagnosis.change && diagnosis.managed_by && (
            <FixPullRequest
              investigationId={investigationId}
              incidentId={diagnosis.incident_id}
              where={`${diagnosis.change.target.kind} ${diagnosis.change.target.name} in ${diagnosis.change.target.namespace}`}
            />
          )}

          <ApplyFix investigationId={investigationId} incidentId={diagnosis.incident_id} clusterId={clusterId} target={diagnosis.change?.target ?? null} />

          <Proposals investigationId={investigationId} incidentId={diagnosis.incident_id} />

          {(diagnosis.verify ?? []).length > 0 && (
            <Block title="Check That It Worked">
              <Terminal commands={diagnosis.verify ?? []} />
            </Block>
          )}

          <WhatChanged changes={diagnosis.changes} clusterId={clusterId} />

          <Block title="Why It Happens">
            <p className="text-muted">
              <RichText text={diagnosis.explanation} />
            </p>
          </Block>

          <Evidence diagnosis={diagnosis} clusterId={clusterId} />

          {diagnosis.prevention && (
            <Block title="Prevent It Next Time">
              <p className="text-muted">
                <RichText text={diagnosis.prevention} />
              </p>
            </Block>
          )}

          {diagnosis.related.length > 0 && (
            <Block title="Impact">
              <ul className="flex flex-col gap-1 text-muted">
                {diagnosis.related.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </Block>
          )}

          <Block title="Affected Resources">
            {diagnosis.affected.length === 0 ? (
              <p className="text-sm text-muted">No other resources are affected</p>
            ) : (
              <ul className="flex flex-col gap-1.5">
                {diagnosis.affected.map((ref) => (
                  <AffectedResource key={ref} clusterId={clusterId} resource={ref} />
                ))}
              </ul>
            )}
          </Block>

          <AnsweredBy answer={diagnosis} />
          {diagnosis.note && <p className="text-sm text-warning">{diagnosis.note}</p>}

          <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
            {onAsk && (
              <button
                type="button"
                onClick={onAsk}
                className="inline-flex items-center gap-2 text-sm font-medium text-accent hover:underline"
              >
                <SparkleIcon />
                Ask about this issue
              </button>
            )}
            <ShareReport investigationId={investigationId} incidentId={diagnosis.incident_id} />
          </div>
        </div>
      )}
    </li>
  );
}

/** One affected object: its ref opens it in Cluster Manager, and a second link shows it on the Map. */
function AffectedResource({ clusterId, resource }: { clusterId: string; resource: string }) {
  const manager = managerHref(clusterId, resource);
  const quiet = "text-sm text-muted underline-offset-2 transition-colors hover:text-accent hover:underline";
  return (
    <li className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
      {manager ? (
        <ProductLink plain="break-all font-mono text-sm text-subtle" href={manager} title="Open in Cluster Manager" className="break-all font-mono text-sm text-fg underline decoration-border underline-offset-4 transition-colors hover:text-accent hover:decoration-accent">
          {resource}
        </ProductLink>
      ) : (
        <span className="break-all font-mono text-sm text-subtle">{resource}</span>
      )}
      <span className="flex gap-3">
        {manager && (
          <ProductLink href={manager} aria-label={`Open ${resource} in Cluster Manager`} className={quiet}>
            Manager
          </ProductLink>
        )}
        <ProductLink href={mapHref(clusterId, resource)} aria-label={`Show ${resource} on the Cluster Map`} className={quiet}>
          Map
        </ProductLink>
      </span>
    </li>
  );
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h4 className="text-sm font-semibold text-fg">{title}</h4>
      {children}
    </section>
  );
}
