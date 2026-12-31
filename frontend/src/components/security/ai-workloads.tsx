"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { ChevronDownIcon, ChevronIcon } from "@/components/icons";
import { objectHref, SeverityPill } from "@/components/security/shared";
import { control } from "@/components/settings/fields";
import { ErrorState, SkeletonRows } from "@/components/states";
import { CodeBlock } from "@/components/ui";
import { aiPostureApi, type AiRole, type AiWorkload } from "@/lib/security-api";

const ROLES: Record<AiRole, string> = { "mcp-server": "MCP server", agent: "Agent", "model-server": "Model server", gpu: "GPU workload" };
const ORDER: AiRole[] = ["agent", "mcp-server", "model-server", "gpu"];

function Row({ cluster, workload }: { cluster: string; workload: AiWorkload }) {
  const [open, setOpen] = useState(false);
  const worst = workload.checks[0]?.severity;
  const href = objectHref(cluster, workload);
  return (
    <li className="border-t border-border/70 first:border-t-0">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="grid w-full items-center gap-x-4 gap-y-1 px-4 py-3 text-left text-sm hover:bg-surface md:grid-cols-[minmax(0,1.4fr)_130px_minmax(0,1fr)_150px]">
        <span className="flex min-w-0 items-center gap-2">
          {open ? <ChevronDownIcon className="shrink-0 text-subtle" /> : <ChevronIcon className="shrink-0 text-subtle" />}
          <span className="flex min-w-0 flex-col">
            <span className="truncate font-mono text-[13px]">
              {workload.namespace}/{workload.name}
            </span>
            <span className="truncate text-xs text-subtle">{workload.why}</span>
          </span>
        </span>
        <span className="text-muted">{ROLES[workload.role]}</span>
        <span className="truncate text-muted">
          {[workload.gpus ? `${workload.gpus} GPU` : null, workload.secrets ? `${workload.secrets} ${workload.secrets === 1 ? "Secret" : "Secrets"}` : null, workload.exposed ? "Reachable from outside" : null]
            .filter(Boolean)
            .join(" · ") || "No GPU, no Secrets"}
        </span>
        <span className="flex items-center gap-2">
          {worst ? (
            <>
              <SeverityPill severity={worst} />
              <span className="text-muted">
                {workload.checks.length} to fix
              </span>
            </>
          ) : (
            <span className="text-healthy">Nothing to fix</span>
          )}
        </span>
      </button>
      {open && (
        <div className="flex flex-col gap-4 border-t border-border/70 bg-surface/50 px-4 py-4 text-sm">
          <p className="text-xs text-subtle">
            {workload.kind}, service account <span className="font-mono">{workload.service_account}</span>, {workload.images.join(", ")}
            {href && (
              <>
                {" · "}
                <a href={href} className="text-accent hover:underline">
                  Open in Cluster Manager
                </a>
              </>
            )}
          </p>
          {workload.checks.length === 0 && <p className="text-muted">None of KubeiQ&apos;s checks found something this workload can reach and should not.</p>}
          {workload.checks.map((check) => (
            <div key={check.id} className="flex flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <SeverityPill severity={check.severity} />
                <span className="font-medium">{check.title}</span>
              </div>
              <p className="max-w-3xl text-muted">{check.detail}</p>
              <p className="max-w-3xl">{check.fix}</p>
              {check.fix_yaml && <CodeBlock text={check.fix_yaml} className="max-h-72" />}
            </div>
          ))}
        </div>
      )}
    </li>
  );
}

/** AI workloads: the agents, MCP servers and model servers in the cluster, and what each could reach. */
export function AiWorkloadsView({ cluster }: { cluster: string }) {
  const data = useQuery({ queryKey: ["security-ai", cluster], queryFn: () => aiPostureApi.get(cluster) });
  const [role, setRole] = useState<AiRole | "all">("all");
  if (data.isPending) return <SkeletonRows rows={6} />;
  if (data.error) return <ErrorState title="The AI workloads did not load" error={data.error} onRetry={() => data.refetch()} />;
  const { workloads, declared, notes, problem } = data.data;
  const shown = workloads.filter((w) => role === "all" || w.role === role);
  const count = (r: AiRole) => workloads.filter((w) => w.role === r).length;

  return (
    <div className="flex flex-col gap-6">
      {problem && <p className="rounded-lg bg-danger-soft px-4 py-3 text-sm text-danger">The cluster could not be read: {problem}</p>}
      {notes.map((note) => (
        <p key={note} className="rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          {note}
        </p>
      ))}
      {workloads.length === 0 && !problem ? (
        <section className="flex max-w-2xl flex-col gap-3 rounded-lg border border-border p-6 text-sm text-muted">
          <h2 className="text-lg font-semibold text-fg">No AI Workloads Found</h2>
          <p>
            KubeiQ looks for MCP servers, agent frameworks, model servers and pods that use a GPU, by their images, names and labels. To mark one it missed, put the
            label <span className="font-mono text-xs">kubeiq.io/ai-role</span> on its pod template with the value <span className="font-mono text-xs">agent</span>,{" "}
            <span className="font-mono text-xs">mcp-server</span> or <span className="font-mono text-xs">model-server</span>.
          </p>
        </section>
      ) : (
        <section className="flex flex-col gap-3">
          <p className="max-w-3xl text-sm text-muted">
            An agent acts on the text it reads. These checks show what each one could reach if that text were hostile: the network, the Kubernetes API, the node and its
            Secrets.
          </p>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
            {ORDER.filter((r) => count(r) > 0).map((r) => (
              <span key={r}>
                <span className="font-semibold tabular-nums">{count(r)}</span> <span className="text-muted">{ROLES[r]}{count(r) === 1 ? "" : "s"}</span>
              </span>
            ))}
            <select aria-label="Show" value={role} onChange={(e) => setRole(e.target.value as AiRole | "all")} className={`${control} sm:ml-auto`}>
              <option value="all">All kinds</option>
              {ORDER.map((r) => (
                <option key={r} value={r}>
                  {ROLES[r]}s
                </option>
              ))}
            </select>
          </div>
          <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
            {shown.length === 0 && <li className="px-4 py-6 text-sm text-muted">None of this kind</li>}
            {shown.map((w) => (
              <Row key={`${w.kind}/${w.namespace}/${w.name}`} cluster={cluster} workload={w} />
            ))}
          </ul>
        </section>
      )}
      {declared.length > 0 && (
        <section className="flex flex-col gap-2">
          <h2 className="text-base font-semibold">Declared to an Operator</h2>
          <p className="text-sm text-muted">Agents, tool servers and models that kagent or KServe were asked to run.</p>
          <ul className="flex flex-col overflow-hidden rounded-lg border border-border text-sm">
            {declared.map((d) => (
              <li key={`${d.kind}/${d.namespace}/${d.name}`} className="flex flex-wrap gap-x-4 border-t border-border/70 px-4 py-2.5 first:border-t-0">
                <span className="font-mono text-[13px]">
                  {d.namespace ? `${d.namespace}/` : ""}
                  {d.name}
                </span>
                <span className="text-muted">{d.kind}</span>
                <span className="text-subtle">{ROLES[d.role]}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <p className="max-w-3xl text-xs text-subtle">
        To keep new agents from getting these, draft the three policies for AI workloads under <a href="#policies" className="text-accent hover:underline">Policies</a> and limit them to pods labelled kubeiq.io/ai-role.
      </p>
    </div>
  );
}
