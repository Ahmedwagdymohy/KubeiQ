"use client";

import { useMutation, useQueryClient, type UseMutationResult, type UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { useConfirm } from "@/components/dialog";
import { SourceCard, Step } from "@/components/settings/cluster-parts";
import { primaryButton, QueryState, secondaryButton } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Dot, Terminal } from "@/components/ui";
import type { Cluster, CloudCheck } from "@/lib/api";

/** Save what KubeiQ reads from one cloud; its clusters then show up everywhere. */
export function useSaveCloud<S, T>(cloud: "gke" | "eks" | "aks", put: (scopes: S[]) => Promise<T>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: put,
    onSuccess: (data) => {
      queryClient.setQueryData(["settings", cloud], data);
      for (const key of [["clusters"], ["projects"], ["plan"]]) queryClient.invalidateQueries({ queryKey: key });
    },
  });
}

/** Step 2 of every cloud: who this server is there, and what to run when it is nobody yet. */
export function IdentityStep({
  title,
  query,
  ready,
  who,
  error,
  children,
}: {
  title: string;
  query: UseQueryResult<unknown>;
  ready: boolean;
  /** the account KubeiQ runs as, when it has one */
  who: string | null;
  error: string | null;
  children: ReactNode;
}) {
  return (
    <Step n={2} title={title}>
      <QueryState query={query} rows={2} title="The identity of this server did not load" />
      {query.data !== undefined && (
        <>
          <p className="flex items-start gap-2 text-sm">
            <span className="pt-1.5">
              <Dot tone={ready ? "healthy" : "warning"} />
            </span>
            {who ? (
              <span className="min-w-0 break-words">
                KubeiQ runs as <code className="break-all font-mono text-xs">{who}</code>
              </span>
            ) : (
              <span className="min-w-0 break-words">{error}</span>
            )}
          </p>
          {children}
        </>
      )}
    </Step>
  );
}

/** Steps 3 and 4 of every cloud: test each cluster, then save. */
export function CheckAndAdd({
  what,
  tool,
  ready,
  check,
  result,
  onCheck,
  save,
}: {
  /** "Project", "Region", "Subscription" */
  what: string;
  /** the cloud's command line tool */
  tool: string;
  ready: boolean;
  check: { isPending: boolean; error: unknown };
  result: CloudCheck | undefined;
  onCheck: () => void;
  save: { isPending: boolean; error: unknown };
}) {
  return (
    <>
      <Step n={3} title="Check Access">
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className={secondaryButton} disabled={!ready || check.isPending} onClick={onCheck}>
            {check.isPending ? "Checking" : result ? "Check Again" : "Check"}
          </button>
          {!result && !check.isPending && (
            <span className="text-[13px] text-subtle">
              Lists the {what.toLowerCase()}&apos;s clusters and tests that KubeiQ can read each one
            </span>
          )}
        </div>
        {Boolean(check.error) && <p className="text-sm text-danger">{(check.error as Error).message}</p>}
        {result && <CheckResult result={result} what={what} tool={tool} />}
      </Step>

      <Step n={4} title={`Add the ${what}`}>
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" className={`${primaryButton} self-start`} disabled={save.isPending || !ready}>
            {save.isPending ? "Adding" : `Add ${what}`}
          </button>
          {Boolean(save.error) && <span className="text-sm text-danger">{(save.error as Error).message}</span>}
        </div>
      </Step>
    </>
  );
}

/** Each cluster with its state, and the exact commands for what is missing. */
export function CheckResult({ result, what, tool }: { result: CloudCheck; what: string; tool: string }) {
  if (result.error)
    return (
      <div className="flex flex-col gap-2">
        <p className="break-words rounded-lg bg-warning-soft px-3 py-2 text-[13px] text-fg">{result.error}</p>
        {result.commands.length > 0 && <Terminal commands={result.commands} />}
      </div>
    );
  if (result.clusters.length === 0)
    return (
      <p className="text-[13px] text-muted">
        No clusters in this {what.toLowerCase()} yet. KubeiQ adds new ones as they appear
      </p>
    );
  const missing = result.clusters.filter((c) => c.commands.length > 0);
  return (
    <div className="flex flex-col gap-3">
      <ul className="flex flex-col gap-1.5">
        {result.clusters.map((c) => (
          <li key={`${c.location}/${c.name}`} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-sm">
            <Dot tone={c.can_read === false ? "warning" : c.reachable ? "healthy" : "critical"} />
            <span className="font-medium">{c.name}</span>
            <span className="text-xs text-subtle">{c.location}</span>
            <span className="min-w-0 break-words text-xs text-muted">
              {c.commands.length > 0
                ? "Needs read access"
                : c.reachable && c.can_read !== false
                  ? `Ready, Kubernetes ${c.version}`
                  : c.error}
            </span>
          </li>
        ))}
      </ul>
      {missing.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-[13px] text-muted">
            Grant read access (no Secrets) in {missing.length === 1 ? "this cluster" : "each of these clusters"}, from
            anywhere {tool} and kubectl work with your own admin access, then check again:
          </p>
          {missing.map((c) => (
            <div key={`${c.location}/${c.name}`} className="flex flex-col gap-2">
              {missing.length > 1 && <span className="text-[13px] font-medium">{c.name}</span>}
              <Terminal commands={c.commands} />
            </div>
          ))}
          {missing.some((c) => c.commands.some((x) => x.includes("authenticationMode"))) && (
            <p className="text-[13px] text-subtle">
              The first command turns on access entries beside the cluster&apos;s aws-auth ConfigMap, which keeps
              working. AWS does not let you turn them off again. Wait until the update ends before the next one
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/** One saved project, region or subscription, under "Where clusters come from". */
export function ScopeCard<R extends CloudCheck>({
  title,
  kind,
  what,
  tool,
  cloud,
  error,
  clusters,
  skipped = [],
  check,
  removing,
  onRemove,
}: {
  title: string;
  kind: string;
  what: string;
  tool: string;
  cloud: string;
  error: string | null;
  clusters: Cluster[];
  skipped?: { name: string; location: string; reason: string }[];
  check: UseMutationResult<R, Error, void>;
  removing: boolean;
  onRemove: (callbacks: { onSuccess: () => void; onError: (e: unknown) => void }) => void;
}) {
  const confirm = useConfirm();
  const toast = useToast();
  return (
    <SourceCard
      title={title}
      kind={kind}
      removing={removing}
      onRemove={async () => {
        const text = `KubeiQ stops reading this ${what.toLowerCase()}'s clusters. Nothing changes in ${cloud}.`;
        if (await confirm({ title: `Remove ${title}?`, text, action: "Remove" }))
          onRemove({
            onSuccess: () => toast(`Removed ${title}`),
            onError: (e) => toast.error((e as Error).message),
          });
      }}
    >
      {error && <p className="break-words text-[13px] text-warning">{error}</p>}
      <p className="break-words text-[13px] text-muted">
        {clusters.length ? clusters.map((c) => c.name).join(", ") : error ? "" : `No clusters KubeiQ can use in this ${what.toLowerCase()}`}
      </p>
      {skipped.map((s) => (
        <p key={`${s.location}/${s.name}`} className="break-words text-[13px] text-subtle">
          <span className="font-medium text-warning">{s.name}</span> is not connected. {s.reason}
        </p>
      ))}
      <button
        type="button"
        className={`${secondaryButton} self-start`}
        disabled={check.isPending}
        onClick={() => check.mutate()}
      >
        {check.isPending ? "Checking" : "Check Access"}
      </button>
      {check.error && <p className="text-sm text-danger">{check.error.message}</p>}
      {check.data && <CheckResult result={check.data} what={what} tool={tool} />}
    </SourceCard>
  );
}
