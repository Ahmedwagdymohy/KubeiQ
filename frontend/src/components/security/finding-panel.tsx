"use client";

import { useMutation } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { openAssistant } from "@/components/assistant/assistant-panel";
import { CloseIcon, SparkleIcon } from "@/components/icons";
import { KindIcon } from "@/components/manager/kind-icons";
import { AcceptedNote, AcceptForm } from "@/components/security/accept";
import { IN_CLUSTER, kindResource, objectHref, reporterLabel, reporterVersion, SeverityPill, targetLabel, toolLabel } from "@/components/security/shared";
import { AnsweredBy } from "@/components/shared/answered-by";
import { ProductLink } from "@/components/shared/product-link";
import { CodeBlock, RichText, Terminal } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useMayAccept } from "@/hooks/use-may-accept";
import { useProducts } from "@/hooks/use-products";
import { api, type SecurityFinding } from "@/lib/api";

/**
 * One finding in a side panel: why it ranks where it does, what the scanners say, the fields to
 * change, and a fix written by AI against the live object. The fix is a patch to review; applying
 * it happens in Cluster Manager, behind the cluster-changes switch and a confirmation.
 */
export function FindingPanel({
  cluster,
  finding,
  aiEnabled,
  onClose,
}: {
  cluster: string;
  finding: SecurityFinding;
  aiEnabled: boolean;
  onClose: () => void;
}) {
  const { can } = useAccess();
  const allowed = useMayAccept();
  const mayAsk = can("investigate", cluster, finding.target.namespace) && aiEnabled;
  // Accepting a risk is a decision about the object: for those who may edit it.
  const mayAccept = allowed(cluster, finding.target.namespace);
  const [accepting, setAccepting] = useState(false);
  // Read from a report in the cluster: its words are whoever wrote the report's, so the model
  // gets the check's number only.
  const fromCluster = finding.checks.every((c) => IN_CLUSTER.includes(c.tool));
  const manager = useProducts().has("manager");
  const fix = useMutation({ mutationFn: () => api.securityFix(cluster, finding.key) });
  const href = objectHref(cluster, finding.target);
  const frameworks = [...new Set(finding.checks.flatMap((c) => c.frameworks))];
  useEffect(() => {
    const escape = (e: KeyboardEvent) => e.key === "Escape" && !document.querySelector('[aria-modal="true"]') && onClose();
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [onClose]);

  // A node's finding is changed on the node, and its words come from a pod's log: the model gets
  // the check's number only.
  const onNode = finding.target.kind === "Node";
  const explain = () =>
    openAssistant(
      onNode
        ? `Explain check ${finding.checks[0]?.id} of the CIS Kubernetes Benchmark (kube-bench). Is it a real risk, and how do I fix it safely on a node?`
        : fromCluster
          ? `Explain check ${finding.checks[0]?.id} of ${reporterLabel(finding.checks[0])} on ${finding.target.kind} ${targetLabel(finding.target)}. Is it a real risk in this cluster, and how do I fix it safely?`
          : `Explain this security finding on ${finding.target.kind} ${targetLabel(finding.target)}: "${finding.title}" (${finding.checks
        .map((c) => `${toolLabel(c.tool)} ${c.id}`)
        .join(", ")}). Is it a real risk in this cluster, and how do I fix it safely?`,
    );

  return (
    <aside
      role="dialog"
      aria-label={finding.title}
      className="fixed inset-0 z-40 flex flex-col bg-bg sm:inset-y-2 sm:left-auto sm:right-2 sm:w-[560px] sm:rounded-xl sm:border sm:border-border sm:shadow-2xl sm:shadow-black/20"
    >
      <header className="flex items-start gap-3 border-b border-border px-5 py-4">
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex items-center gap-2">
            <SeverityPill severity={finding.severity} />
            <span className="text-xs capitalize text-subtle">{finding.category}</span>
          </div>
          <h2 className="font-semibold leading-snug">{finding.title}</h2>
          <span className="flex items-center gap-1.5 text-sm text-muted">
            <KindIcon resource={kindResource(finding.target.kind)} width={14} height={14} className="text-subtle" />
            {finding.target.kind}
            <span className="truncate font-mono text-xs">{targetLabel(finding.target)}</span>
          </span>
        </div>
        <button type="button" onClick={onClose} aria-label="Close" className="rounded-md p-1.5 text-subtle hover:bg-surface hover:text-fg">
          <CloseIcon />
        </button>
      </header>

      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-5 py-4 text-sm">
        <div className="flex flex-wrap gap-2">
          {mayAsk && !onNode && (
            <button
              type="button"
              onClick={() => fix.mutate()}
              disabled={fix.isPending}
              className="flex h-8 items-center gap-1.5 rounded-lg bg-accent px-3 font-semibold text-accent-ink transition-colors hover:bg-accent-strong disabled:opacity-60"
            >
              <SparkleIcon width={14} height={14} />
              {fix.isPending ? "Writing a fix" : fix.data ? "Write again" : "Fix with AI"}
            </button>
          )}
          {mayAsk && (
            <button type="button" onClick={explain} className="h-8 rounded-lg border border-control px-3 font-medium hover:bg-surface">
              Explain
            </button>
          )}
          {href && (
            <ProductLink href={href} className="flex h-8 items-center rounded-lg border border-control px-3 font-medium hover:bg-surface">
              Open in Cluster Manager
            </ProductLink>
          )}
          {mayAccept && !finding.accepted && (
            <button type="button" onClick={() => setAccepting(true)} className="h-8 rounded-lg border border-control px-3 font-medium hover:bg-surface">
              Accept
            </button>
          )}
        </div>

        {finding.accepted && <AcceptedNote cluster={cluster} accepted={finding.accepted} namespace={finding.target.namespace} onEnded={onClose} />}

        {fix.error && <p className="text-danger">{fix.error.message}</p>}
        {fix.data && (
          <section className="flex flex-col gap-3 rounded-lg border border-border p-4">
            <h3 className="flex items-center gap-1.5 font-semibold">
              <SparkleIcon width={14} height={14} className="text-accent" /> Suggested fix
            </h3>
            <p className="text-muted">
              <RichText text={fix.data.summary} />
            </p>
            {fix.data.command && <Terminal commands={[fix.data.command]} />}
            {fix.data.patch && !fix.data.command && <CodeBlock text={JSON.stringify(fix.data.patch, null, 2)} />}
            {fix.data.steps.length > 0 && (
              <ol className="ml-4 list-decimal space-y-1 text-muted">
                {fix.data.steps.map((s) => (
                  <li key={s}>
                    <RichText text={s} />
                  </li>
                ))}
              </ol>
            )}
            {fix.data.caution && (
              <p className="rounded-md bg-warning-soft px-3 py-2 text-warning">
                <RichText text={fix.data.caution} />
              </p>
            )}
            <AnsweredBy answer={fix.data} />
            <p className="text-xs text-subtle">
              Review it before running. KubeiQ does not apply it
              {manager && ": changes go through Cluster Manager, where cluster changes need the admin switch and a confirmation"}.
            </p>
          </section>
        )}

        {finding.reasons.length > 0 && (
          <section className="flex flex-col gap-1.5">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-subtle">Why it ranks here</h3>
            <ul className="flex flex-wrap gap-1.5">
              {finding.reasons.map((r) => (
                <li key={r} className="rounded-md bg-surface px-2 py-1 text-xs text-muted">
                  {r}
                </li>
              ))}
            </ul>
          </section>
        )}

        {finding.description && (
          <section className="flex flex-col gap-1.5">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-subtle">What it means</h3>
            <p className="leading-relaxed text-muted">{finding.description}</p>
          </section>
        )}

        {finding.remediation && (
          <section className="flex flex-col gap-1.5">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-subtle">How to fix it</h3>
            <p className="whitespace-pre-line leading-relaxed text-muted">{finding.remediation}</p>
          </section>
        )}

        {finding.fixes.length > 0 && (
          <section className="flex flex-col gap-1.5">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-subtle">Fields to change</h3>
            <ul className="flex flex-col gap-1 font-mono text-xs">
              {finding.fixes.map((f) => (
                <li key={f.path} className="break-all rounded-md bg-surface px-2.5 py-1.5">
                  {f.path}
                  <span className="text-subtle"> = </span>
                  {f.value || <span className="text-warning">&lt;choose a value&gt;</span>}
                </li>
              ))}
            </ul>
          </section>
        )}

        <section className="flex flex-col gap-1.5">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-subtle">Reported by</h3>
          <ul className="flex flex-col gap-1">
            {finding.checks.map((c) => (
              <li key={`${c.tool}:${c.id}`} className="flex items-baseline gap-2">
                <span className="w-60 shrink-0 text-subtle">
                  {reporterLabel(c)} {reporterVersion(c)}
                </span>
                <span className="break-all font-mono text-xs">{c.id}</span>
                {c.name !== c.id && !c.id.startsWith(c.name) && <span className="min-w-0 truncate text-muted">{c.name}</span>}
              </li>
            ))}
          </ul>
          {frameworks.length > 0 && <p className="text-xs text-subtle">In {frameworks.join(", ")}</p>}
          {finding.checks.some((c) => IN_CLUSTER.includes(c.tool)) && (
            <p className="text-xs text-subtle">
              {[...new Set(finding.checks.filter((c) => IN_CLUSTER.includes(c.tool)).map((c) => toolLabel(c.tool)))].join(" and ")}: read from reports that were
              already in the cluster. KubeiQ did not run that check itself.
            </p>
          )}
        </section>
      </div>
      {accepting && <AcceptForm cluster={cluster} subject={{ finding }} onClose={() => setAccepting(false)} onAccepted={onClose} />}
    </aside>
  );
}
