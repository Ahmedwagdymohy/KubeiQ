"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { control, primaryButton, secondaryButton } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { autofixApi, type AutofixRun } from "@/lib/autofix-api";

const POLL_MS = 30_000;

/**
 * Fixes KubeiQ prepared and may not apply until someone approves (ADR 0070). Shown above Cluster
 * Doctor while any wait; people who may not fix in that namespace see them without the buttons.
 */
export function AutofixRequests() {
  const me = useMe();
  const waiting = useQuery({
    queryKey: ["autofix", "pending"],
    queryFn: () => autofixApi.runs(true),
    enabled: Boolean(me.data?.changes_enabled),
    refetchInterval: POLL_MS,
  });
  if (!waiting.data?.length) return null;
  return (
    <section aria-label="Fixes waiting for approval" className="border-b border-border bg-surface px-4 py-3 sm:px-6">
      <ul className="mx-auto flex max-w-[1152px] flex-col gap-3">
        {waiting.data.map((run) => (
          <Request key={run.id} run={run} />
        ))}
      </ul>
    </section>
  );
}

function Request({ run }: { run: AutofixRun }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [typed, setTyped] = useState("");
  const decide = useMutation({
    mutationFn: (approve: boolean) => autofixApi.decide(run.id, approve, run.confirm_name ? typed.trim() : undefined),
    onSuccess: (_, approve) => toast(approve ? "Approved. KubeiQ applies it and checks whether it worked" : "Rejected"),
    onError: (e) => toast.error((e as Error).message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["autofix"] }),
  });
  const needsName = Boolean(run.confirm_name) && typed.trim() !== run.confirm_name;
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
      <div className="flex min-w-[240px] flex-1 flex-col gap-0.5">
        <span>
          <span className="font-medium">KubeiQ asks to fix </span>
          <span className="font-mono text-[13px]">{run.workload}</span>
        </span>
        <span className="text-muted">
          {run.problem}. {run.summary}
        </span>
        <span className="text-[13px] text-subtle">
          Asked <TimeAgo value={run.created_at} />
          {run.expires_at && (
            <span suppressHydrationWarning>
              , waits until {new Date(run.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
            </span>
          )}
          .{" "}
          <Link href={`/doctor?cluster=${encodeURIComponent(run.cluster_id)}&namespace=${encodeURIComponent(run.namespace)}`} className="font-medium text-accent hover:underline">
            Investigate first
          </Link>
        </span>
      </div>
      {run.can_decide && (
        <div className="flex flex-wrap items-center gap-2">
          {run.confirm_name && (
            <input
              aria-label={`Type ${run.confirm_name} to approve`}
              placeholder={`Type ${run.confirm_name}`}
              className={`${control} w-44`}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
            />
          )}
          <button type="button" className={secondaryButton} disabled={decide.isPending} onClick={() => decide.mutate(false)}>
            Reject
          </button>
          <button type="button" className={primaryButton} disabled={decide.isPending || needsName} onClick={() => decide.mutate(true)}>
            Approve
          </button>
        </div>
      )}
    </li>
  );
}
