"use client";


import { managerHref } from "@/components/doctor/resource-links";
import { ProductLink } from "@/components/shared/product-link";
import type { AgentStep, Diagnosis, EvidenceItem } from "@/lib/api";

const KIND_LABEL: Record<EvidenceItem["kind"], string> = {
  log: "Log",
  event: "Event",
  status: "Status",
  spec: "Spec",
};

/** Where to look at the item itself: the object's Logs or Events tab in Cluster Manager. */
function hrefOf(cluster: string, item: EvidenceItem): string | null {
  const href = managerHref(cluster, item.ref);
  if (!href) return null;
  const isPod = item.ref.startsWith("Pod/");
  const tab = item.kind === "log" && isPod ? "logs" : item.kind === "event" ? "events" : null;
  return tab ? `${href}&tab=${tab}` : href;
}

/** What the model read, in words: "Logs of pod web-abc", not a tool name. */
function describeStep(step: AgentStep): string {
  const a = step.arguments as Record<string, string | undefined>;
  const name = a.pod ?? a.name ?? "";
  const ns = a.namespace ? ` in ${a.namespace}` : "";
  switch (step.tool) {
    case "get_pod_logs":
      return `Logs of pod ${name}${a.container ? ` (${a.container})` : ""}`;
    case "describe_pod":
      return `Pod ${name}`;
    case "get_events":
      return name ? `Events of ${name}` : `Events${ns}`;
    case "describe_workload":
      return `${a.kind ?? "Workload"} ${name}`;
    case "list_pods":
      return `Pods${ns}`;
    case "describe_service":
      return `Service ${name}`;
    case "get_configmap":
      return `ConfigMap ${name}`;
    case "describe_node":
      return `Node ${name}`;
    default:
      // A tool of an outside system (MCP Sources): ext_<system>_<tool>.
      if (step.tool.startsWith("ext_")) return `Outside tool ${step.tool.slice(4).replaceAll("_", " ")}`;
      return step.tool.replaceAll("_", " ");
  }
}

/**
 * The proof under a root cause: the exact log line, event or field that led to it, each with a
 * link to the object. Says so plainly when there is little to show.
 */
export function Evidence({ diagnosis, clusterId }: { diagnosis: Diagnosis; clusterId: string }) {
  const proof = diagnosis.proof ?? []; // missing on reports saved before it existed
  const steps = diagnosis.agent_steps.filter((s) => s.ok);
  const thin = proof.length === 0 && steps.length === 0;
  const count = proof.length + (steps.length ? 1 : 0);
  return (
    <details className="group rounded-lg border border-border bg-bg">
      <summary className="flex cursor-pointer select-none items-center gap-2 rounded-lg px-4 py-2.5 text-sm font-semibold text-fg">
        <span aria-hidden="true" className="text-subtle transition-transform group-open:rotate-90">
          ›
        </span>
        <span className="group-open:hidden">Show Evidence</span>
        <span className="hidden group-open:inline">Evidence</span>
        <span className="font-normal text-subtle">
          {thin ? "little to show" : `${count} ${count === 1 ? "item" : "items"}`}
        </span>
      </summary>
      <div className="flex flex-col gap-4 border-t border-border px-4 py-4">
        {thin && (
          <p className="text-sm text-muted">
            KubeiQ saw the symptom but found nothing that proves a cause. Treat this result as a
            starting point: open the object and check its logs and events.
          </p>
        )}
        {proof.length > 0 && (
          <ul className="flex flex-col gap-3">
            {proof.map((item, i) => {
              const href = hrefOf(clusterId, item);
              const name = item.ref.split("/").at(-1);
              return (
                <li key={`${item.kind}:${item.ref}:${i}`} className="flex flex-col gap-1.5">
                  <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
                    <span className="text-xs font-semibold uppercase tracking-wide text-subtle">
                      {KIND_LABEL[item.kind]}
                    </span>
                    <span className="text-fg">
                      {item.title}
                      {item.line ? `, line ${item.line}` : ""}
                      {item.count && item.count > 1 ? `, ${item.count.toLocaleString()} times` : ""}
                    </span>
                    <ProductLink href={href} plain="font-mono text-xs text-subtle" className="font-mono text-xs text-accent hover:underline">
                      {name}
                    </ProductLink>
                  </div>
                  <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-border bg-surface px-3 py-2 font-mono text-[13px] leading-relaxed text-fg/90">
                    {item.text}
                  </pre>
                </li>
              );
            })}
          </ul>
        )}
        {steps.length > 0 && (
          <div className="flex flex-col gap-1.5">
            <h5 className="text-xs font-semibold uppercase tracking-wide text-subtle">Looked At</h5>
            <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted">
              {steps.map((step, i) => (
                <li key={`${step.tool}:${i}`}>{describeStep(step)}</li>
              ))}
            </ul>
          </div>
        )}
        {diagnosis.confidence_reasons.length > 0 && (
          <p className="text-[13px] text-subtle">
            Confidence {diagnosis.confidence}%: {diagnosis.confidence_reasons.join("; ").toLowerCase()}
          </p>
        )}
      </div>
    </details>
  );
}
