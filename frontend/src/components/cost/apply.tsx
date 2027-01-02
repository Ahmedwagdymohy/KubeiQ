"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { money, TD, TH } from "@/components/cost/shared";
import { Modal } from "@/components/dialog";
import { Diff } from "@/components/diff";
import { ChangeImpact } from "@/components/manager/change-impact";
import { primaryButton, secondaryButton } from "@/components/settings/fields";
import { SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useProducts } from "@/hooks/use-products";
import { api, type LedgerEntry, type Recommendation } from "@/lib/api";

const RESOURCES: Record<string, string> = { Deployment: "deployments", StatefulSet: "statefulsets", DaemonSet: "daemonsets" };
const WATCH: [number, string][] = [
  [30, "30 minutes"],
  [60, "1 hour"],
  [240, "4 hours"],
  [1440, "24 hours"],
];
const KEYS = ["cost-rightsizing", "cost-savings", "cost-report", "cost-ledger"];

function ProductionName({ name, typed, onTyped }: { name: string; typed: string; onTyped: (value: string) => void }) {
  return (
    <label className="flex flex-col gap-1.5 rounded-lg bg-danger-soft p-3 text-sm">
      <span>
        This is a production cluster. Type <span className="font-mono">{name}</span> to continue
      </span>
      <input className="h-9 rounded-lg border border-control bg-bg px-3 text-sm" value={typed} onChange={(e) => onTyped(e.target.value)} spellCheck={false} autoCapitalize="none" autoComplete="off" aria-label="Cluster name" />
    </label>
  );
}

/**
 * The review before a workload's requests change: the cluster already tried it (a dry run), and
 * the dialog shows exactly what it would store, who else manages the workload and what depends
 * on it. Applying sends that review and nothing else.
 */
export function ReviewDialog({ cluster, rec, onClose }: { cluster: string; rec: Recommendation; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const products = useProducts();
  const [typed, setTyped] = useState("");
  const [watch, setWatch] = useState(60);
  // A review is made for one look at it: never kept, never refreshed behind the reader's back.
  const review = useQuery({
    queryKey: ["cost-review", cluster, rec.namespace, rec.kind, rec.name],
    queryFn: () => api.reviewRightSizing({ cluster_id: cluster, namespace: rec.namespace, kind: rec.kind, name: rec.name }),
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });
  const apply = useMutation({
    mutationFn: () => api.applyCostChange(review.data!.id, watch, review.data!.confirm_name ? typed.trim() : undefined),
    onSuccess: () => {
      toast("Applied. KubeiQ is watching the new pods");
      onClose();
    },
    onSettled: () => {
      for (const key of KEYS) void queryClient.invalidateQueries({ queryKey: [key] });
    },
  });
  const again = () => {
    apply.reset();
    void review.refetch();
  };
  const r = review.data;
  const name = r?.confirm_name ?? null;
  return (
    <Modal
      title="Review Change"
      description={
        <span className="break-words">
          {rec.kind} {rec.name} in {rec.namespace}
        </span>
      }
      onClose={() => !apply.isPending && onClose()}
      wide
    >
      <div className="flex flex-col gap-4 p-5">
        {review.isFetching && (
          <div role="status" aria-label="Asking the cluster">
            <SkeletonRows rows={6} />
          </div>
        )}
        {!review.isFetching && review.error && (
          <>
            <p role="alert" className="break-words text-sm text-danger">
              {review.error.message}
            </p>
            <div className="flex justify-end gap-2">
              <button type="button" className={secondaryButton} onClick={onClose}>
                Cancel
              </button>
              <button type="button" className={primaryButton} onClick={again}>
                Try Again
              </button>
            </div>
          </>
        )}
        {!review.isFetching && !review.error && r && (
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!apply.isPending) apply.mutate();
            }}
          >
            <div className="flex flex-col gap-2">
              <ul className="flex flex-col gap-1 text-sm">
                {r.lines.map((line) => (
                  <li key={`${line.container}/${line.field}`} className="flex flex-wrap items-baseline gap-x-2">
                    <span className="text-muted">
                      {line.field} of {line.container}
                    </span>
                    <span className="font-mono text-[13px]">
                      {line.before ?? "not set"} <span className="text-subtle">to</span> <span className="font-semibold">{line.after ?? "not set"}</span>
                    </span>
                  </li>
                ))}
              </ul>
              <p className="text-sm text-muted">
                {r.monthly >= 0 ? `About ${money(r.monthly, r.currency)} less a month.` : `About ${money(-r.monthly, r.currency)} more a month.`} The cluster tried this change without saving
                it. Nothing has changed yet.
              </p>
            </div>
            {r.owners.map((owner) => (
              <p key={owner.text} className="break-words rounded-lg bg-warning-soft px-3 py-2 text-sm">
                {owner.text}
              </p>
            ))}
            <Diff before={r.before} after={r.after} />
            {r.warnings.map((warning) => (
              <p key={warning} className="text-sm text-muted">
                {warning}.
              </p>
            ))}
            {products.has("manager") && RESOURCES[rec.kind] && (
              <div className="text-sm">
                <ChangeImpact
                  cluster={cluster}
                  objectRef={{ group: "apps", version: "v1", resource: RESOURCES[rec.kind], namespace: rec.namespace, name: rec.name }}
                  kind={rec.kind}
                  action="restart"
                />
              </div>
            )}
            <label className="flex flex-wrap items-center gap-2 text-sm">
              <span>Watch the new pods for</span>
              <select value={watch} onChange={(e) => setWatch(Number(e.target.value))} className="h-9 rounded-lg border border-control bg-bg px-3 text-sm">
                {WATCH.map(([minutes, label]) => (
                  <option key={minutes} value={minutes}>
                    {label}
                  </option>
                ))}
              </select>
              <span className="text-muted">and put the old values back if they are killed for memory, keep restarting or do not fit on a node.</span>
            </label>
            {name && <ProductionName name={name} typed={typed} onTyped={setTyped} />}
            {apply.error && (
              <p role="alert" className="break-words text-sm text-danger">
                {apply.error.message}
              </p>
            )}
            <div className="flex flex-wrap items-center justify-end gap-2">
              <span className="mr-auto text-xs text-subtle">Recorded in the activity log</span>
              <button type="button" className={secondaryButton} onClick={onClose} disabled={apply.isPending}>
                Cancel
              </button>
              {apply.error ? (
                <button type="button" className={primaryButton} onClick={again}>
                  Review Again
                </button>
              ) : (
                <button type="submit" className={primaryButton} disabled={apply.isPending || (name !== null && typed.trim() !== name)}>
                  {apply.isPending ? "Applying" : "Apply Change"}
                </button>
              )}
            </div>
          </form>
        )}
      </div>
    </Modal>
  );
}

const STATUS: Record<LedgerEntry["status"], [string, string]> = {
  applying: ["Waiting for the cluster", "text-fg"],
  dropped: ["Never reached the cluster", "text-muted"],
  applied: ["Being watched", "text-fg"],
  kept: ["In effect", "text-healthy"],
  reverted: ["Taken back by KubeiQ", "text-warning"],
  undone: ["Taken back", "text-muted"],
  changed: ["Changed by someone else", "text-muted"],
  gone: ["Workload deleted", "text-muted"],
  failed: ["Needs a look", "text-danger"],
};

function UndoDialog({ entry, name, onClose }: { entry: LedgerEntry; name: string | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [typed, setTyped] = useState("");
  const undo = useMutation({
    mutationFn: () => api.undoCostChange(entry.id, name ? typed.trim() : undefined),
    onSuccess: () => {
      toast("The old values are back");
      onClose();
    },
    onSettled: () => {
      for (const key of KEYS) void queryClient.invalidateQueries({ queryKey: [key] });
    },
  });
  return (
    <Modal title="Take This Change Back" description={`${entry.kind} ${entry.name} in ${entry.namespace}`} onClose={() => !undo.isPending && onClose()}>
      <form
        className="flex flex-col gap-4 p-5"
        onSubmit={(e) => {
          e.preventDefault();
          if (!undo.isPending) undo.mutate();
        }}
      >
        <ul className="flex flex-col gap-1 text-sm">
          {entry.lines.map((line) => (
            <li key={`${line.container}/${line.field}`} className="flex flex-wrap items-baseline gap-x-2">
              <span className="text-muted">
                {line.field} of {line.container}
              </span>
              <span className="font-mono text-[13px]">
                {line.after ?? "not set"} <span className="text-subtle">back to</span> <span className="font-semibold">{line.before ?? "not set"}</span>
              </span>
            </li>
          ))}
        </ul>
        <p className="text-sm text-muted">Its pods are replaced with new ones again.</p>
        {name && <ProductionName name={name} typed={typed} onTyped={setTyped} />}
        {undo.error && (
          <p role="alert" className="break-words text-sm text-danger">
            {undo.error.message}
          </p>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2">
          <span className="mr-auto text-xs text-subtle">Recorded in the activity log</span>
          <button type="button" className={secondaryButton} onClick={onClose} disabled={undo.isPending}>
            Cancel
          </button>
          <button type="submit" className={primaryButton} disabled={undo.isPending || (name !== null && typed.trim() !== name)}>
            {undo.isPending ? "Taking Back" : "Take Back"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Every change KubeiQ made to requests here: how it ended and what it has saved so far. */
export function Ledger({ cluster }: { cluster: string }) {
  const access = useAccess();
  const [undoing, setUndoing] = useState<LedgerEntry | null>(null);
  const ledger = useQuery({ queryKey: ["cost-ledger", cluster], queryFn: () => api.costLedger(cluster), staleTime: 15_000, refetchInterval: 60_000 });
  const l = ledger.data;
  if (!l || l.entries.length === 0) return null;
  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">Changes KubeiQ Made</h2>
        <span className="text-sm text-muted">
          In effect: about <span className="font-semibold text-fg">{money(l.in_effect_monthly, l.currency)}</span> less a month. Saved so far: about {money(l.saved, l.currency)}
        </span>
      </div>
      <p className="max-w-3xl text-sm text-subtle">
        A saving counts only for hours KubeiQ saw the new values in place and the workload running with them. It looks once an hour, so this is the least that was saved.
        {l.other_currencies.length > 0 && ` Changes made while the price sheet was in ${l.other_currencies.join(", ")} are listed and not in these totals.`}
      </p>
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full min-w-[720px] border-collapse">
          <thead>
            <tr className="border-b border-border">
              <th className={TH}>Workload</th>
              <th className={TH}>Change</th>
              <th className={TH}>A month</th>
              <th className={TH}>Now</th>
              <th className={TH}>By</th>
              <th className={TH} />
            </tr>
          </thead>
          <tbody>
            {l.entries.map((e) => (
              <tr key={e.id} className="border-b border-border last:border-0">
                <td className={TD}>
                  <span className="flex flex-col gap-0.5">
                    <span className="font-mono text-[13px]">{e.name}</span>
                    <span className="text-xs text-subtle">
                      {e.kind} in {e.namespace}
                    </span>
                  </span>
                </td>
                <td className={TD}>
                  <span className="flex flex-col gap-0.5 font-mono text-[13px]">
                    {e.lines.map((line) => (
                      <span key={`${line.container}/${line.field}`}>
                        <span className="font-sans text-muted">{line.field}</span> {line.before ?? "not set"} <span className="text-subtle">to</span> {line.after ?? "not set"}
                      </span>
                    ))}
                  </span>
                </td>
                <td className={`${TD} whitespace-nowrap tabular-nums`}>{e.monthly >= 0 ? `${money(e.monthly, e.currency)} less` : `${money(-e.monthly, e.currency)} more`}</td>
                <td className={TD}>
                  <span className="flex flex-col gap-0.5">
                    <span className={`text-sm font-medium ${STATUS[e.status][1]}`}>{STATUS[e.status][0]}</span>
                    {e.reason && <span className="max-w-xs text-xs text-subtle">{e.reason}</span>}
                  </span>
                </td>
                <td className={TD}>
                  <span className="flex flex-col gap-0.5">
                    <span>{e.username}</span>
                    <TimeAgo value={e.applied_at} className="text-xs text-subtle" />
                  </span>
                </td>
                <td className={`${TD} text-right`}>
                  {e.can_undo && access.can("fix", cluster, e.namespace) && (
                    <button type="button" onClick={() => setUndoing(e)} className="text-sm font-medium text-accent hover:underline">
                      Take Back
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-sm text-subtle">Savings are estimates at the prices of the day each change was made, for the time it was in effect.</p>
      {undoing && <UndoDialog entry={undoing} name={l.confirm_name} onClose={() => setUndoing(null)} />}
    </section>
  );
}
