"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";

import { control, QueryState, secondaryButton, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Dot, PreviewNote, TimeAgo } from "@/components/ui";
import { autofixApi, type Autofix, type AutofixMode, type AutofixPolicy, type AutofixProject, type AutofixRun } from "@/lib/autofix-api";

const KEY = ["autofix"];
const OUTCOME: Record<AutofixRun["status"], { tone: string; text: string }> = {
  pending: { tone: "warning", text: "Waiting for approval" },
  running: { tone: "info", text: "Applying" },
  applied: { tone: "info", text: "Checking" },
  fixed: { tone: "healthy", text: "Fixed" },
  reverted: { tone: "warning", text: "Put back" },
  stuck: { tone: "critical", text: "Needs a look" },
  refused: { tone: "info", text: "Not applied" },
  rejected: { tone: "info", text: "Rejected" },
  expired: { tone: "info", text: "Expired" },
  gone: { tone: "info", text: "No longer needed" },
  retry: { tone: "info", text: "Will look again" },
};

/**
 * Automatic fixes, under the Cluster Changes switch: off until an admin turns them on and
 * chooses, per project, the kinds of fix that may run without a click.
 */
export function AutofixCard() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const state = useQuery({ queryKey: KEY, queryFn: autofixApi.get });
  const runs = useQuery({ queryKey: [...KEY, "runs"], queryFn: () => autofixApi.runs(), enabled: Boolean(state.data?.enabled) });
  const done = (next: Autofix) => {
    queryClient.setQueryData(KEY, next);
    queryClient.invalidateQueries({ queryKey: ["audit"] });
  };
  const save = useMutation({
    mutationFn: autofixApi.save,
    onSuccess: (next) => {
      done(next);
      toast(next.enabled ? "Automatic fixes are on" : "Automatic fixes are off");
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const data = state.data;
  const limits = data && {
    enabled: data.enabled,
    per_cluster_per_hour: data.per_cluster_per_hour,
    per_hour: data.per_hour,
    approval_minutes: data.approval_minutes,
    memory_times: data.memory_times,
    memory_max_mi: data.memory_max_mi,
  };

  return (
    <div className="flex flex-col gap-4 border-t border-border pt-5">
      <div className="flex flex-col gap-1.5">
        <h2 className="text-sm font-medium">Automatic Fixes</h2>
        <p className="text-sm text-muted">
          Let KubeiQ apply the few fixes it is certain about, without a click. It checks what the change touches, applies
          it, looks again whether the problem is gone, and puts the previous values back if it is not. Nothing an AI model
          suggests ever runs on its own
        </p>
        <PreviewNote untried="on a cluster in real use, only on a test cluster" />
      </div>
      <QueryState query={state} rows={2} title="This setting did not load" />
      {data && limits && (
        <>
          {!data.allowed ? (
            <p className="text-sm text-muted">
              Turned off for this install by <span className="font-mono text-[13px]">KUBEIQ_AUTOFIX=false</span>
            </p>
          ) : (
            <Switch
              checked={data.enabled}
              onChange={(enabled) => save.mutate({ ...limits, enabled })}
              label={data.enabled ? "Automatic fixes are on" : "Automatic fixes are off"}
            />
          )}
          {data.enabled && !data.watch_enabled && (
            <p className="text-sm text-warning">
              Watch is off, so nothing is found to fix. Turn it on under{" "}
              <Link href="/settings#notifications" className="font-medium underline">
                Alerts
              </Link>
            </p>
          )}
          {data.enabled && data.allowed && (
            <>
              <div className="flex flex-col gap-3">
                {data.projects.map((project) => (
                  <ProjectRules key={project.project_id} project={project} state={data} onSaved={done} />
                ))}
                {data.projects.length === 0 && <p className="text-sm text-muted">Create a project first: fixes are allowed per project</p>}
              </div>
              <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm text-muted">
                <label className="flex items-center gap-2">
                  At most
                  <input
                    type="number"
                    min={1}
                    max={60}
                    className={`${control} w-16`}
                    defaultValue={data.per_cluster_per_hour}
                    onBlur={(e) => {
                      const value = Number(e.target.value);
                      if (value >= 1 && value <= 60 && value !== data.per_cluster_per_hour) save.mutate({ ...limits, per_cluster_per_hour: value });
                    }}
                  />
                  per cluster per hour
                </label>
                <label className="flex items-center gap-2">
                  Raise a memory limit to at most
                  <input
                    type="number"
                    min={2}
                    max={16}
                    className={`${control} w-16`}
                    defaultValue={data.memory_times}
                    onBlur={(e) => {
                      const value = Number(e.target.value);
                      if (value >= 2 && value <= 16 && value !== data.memory_times) save.mutate({ ...limits, memory_times: value });
                    }}
                  />
                  times what it first was, and never above
                  <input
                    type="number"
                    min={256}
                    max={1048576}
                    step={256}
                    className={`${control} w-24`}
                    defaultValue={data.memory_max_mi}
                    onBlur={(e) => {
                      const value = Number(e.target.value);
                      if (value >= 256 && value <= 1048576 && value !== data.memory_max_mi) save.mutate({ ...limits, memory_max_mi: value });
                    }}
                  />
                  Mi
                </label>
                <button type="button" className={secondaryButton} onClick={() => save.mutate({ ...limits, enabled: false })}>
                  Stop All Automatic Fixes
                </button>
              </div>
              <Results state={data} runs={runs.data ?? []} />
            </>
          )}
        </>
      )}
    </div>
  );
}

function ProjectRules({ project, state, onSaved }: { project: AutofixProject; state: Autofix; onSaved: (next: Autofix) => void }) {
  const toast = useToast();
  const save = useMutation({
    mutationFn: (policies: AutofixPolicy[]) => autofixApi.saveProject(project.project_id, policies),
    onSuccess: onSaved,
    onError: (e) => toast.error((e as Error).message),
  });
  const resume = useMutation({ mutationFn: () => autofixApi.resume(project.project_id), onSuccess: onSaved });
  const by = new Map(project.policies.map((p) => [p.kind, p]));
  const set = (kind: string, next: AutofixPolicy | null) =>
    save.mutate([...project.policies.filter((p) => p.kind !== kind), ...(next ? [next] : [])]);

  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-bg p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-medium">{project.project}</h3>
        <span className="text-[13px] text-subtle">
          {project.policies.length ? `${project.policies.length} of ${state.kinds.length} kinds allowed` : "Nothing runs on its own here"}
        </span>
      </div>
      {project.paused && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-surface px-3 py-2.5 text-sm">
          <span>
            <span className="font-medium text-warning">Paused by KubeiQ.</span> {project.paused}
          </span>
          <button type="button" className={secondaryButton} disabled={resume.isPending} onClick={() => resume.mutate()}>
            Resume
          </button>
        </div>
      )}
      <ul className="flex flex-col divide-y divide-border">
        {state.kinds.map((kind) => {
          const policy = by.get(kind.id);
          return (
            <li key={kind.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 py-2.5">
              <div className="flex min-w-[200px] flex-1 flex-col">
                <span className="text-sm text-fg">{kind.name}</span>
                <span className="text-[13px] text-subtle">{kind.when}</span>
              </div>
              <select
                aria-label={`${kind.name} in ${project.project}`}
                className={`${control} w-36`}
                value={policy?.mode ?? "off"}
                disabled={save.isPending}
                onChange={(e) =>
                  set(
                    kind.id,
                    e.target.value === "off"
                      ? null
                      : { kind: kind.id, mode: e.target.value as AutofixMode, production: policy?.production ?? false },
                  )
                }
              >
                <option value="off">Off</option>
                <option value="approval">Ask first</option>
                <option value="auto">Apply</option>
              </select>
              <label className={`flex items-center gap-2 text-[13px] ${policy ? "text-muted" : "text-subtle"}`}>
                <input
                  type="checkbox"
                  className="accent-[var(--accent)]"
                  checked={policy?.production ?? false}
                  disabled={!policy || save.isPending}
                  onChange={(e) => policy && set(kind.id, { ...policy, production: e.target.checked })}
                />
                Also on production
              </label>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Results({ state, runs }: { state: Autofix; runs: AutofixRun[] }) {
  const { fixed, reverted, stuck, refused } = state.counts;
  const applied = fixed + reverted + stuck;
  if (!applied && !refused && runs.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm text-muted">
        Last 30 days: {applied} applied, {fixed} kept, {reverted + stuck} put back
        {applied ? ` (${Math.round(((reverted + stuck) / applied) * 100)}%)` : ""}, {refused} not applied
      </p>
      <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
        {runs.slice(0, 8).map((run) => (
          <li key={run.id} className="flex flex-col gap-1 px-3.5 py-2.5 text-sm">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <Dot tone={OUTCOME[run.status].tone} label={OUTCOME[run.status].text} />
              <span className="font-medium">{OUTCOME[run.status].text}</span>
              <span className="font-mono text-[13px] text-muted">{run.workload}</span>
              <TimeAgo value={run.created_at} className="ml-auto text-[13px] text-subtle" />
            </div>
            <p className="text-[13px] text-muted">
              {run.summary}
              {run.detail ? `. ${run.detail}` : ""}
            </p>
            {run.investigation_id && (
              <Link href={`/doctor?id=${run.investigation_id}`} className="self-start text-[13px] font-medium text-accent hover:underline">
                See the evidence
              </Link>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
