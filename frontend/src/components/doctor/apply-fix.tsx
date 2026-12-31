"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";

import { Modal } from "@/components/dialog";
import { Diff } from "@/components/diff";
import { Field, input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { Dot, Spinner, TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useMe } from "@/hooks/use-me";
import { api, type Fix, type FixOffer } from "@/lib/api";

const POLL_MS = 2500;
const busy = (fix: Fix) => fix.verdict === "checking" || fix.status === "applying" || fix.status === "undoing";

/**
 * Apply Fix under an incident's command: review the exact change, apply it, see whether it
 * worked, undo it. Shown for the fixes KubeiQ can make itself; people who may not change this
 * namespace see what was applied, not the button.
 */
export function ApplyFix({
  investigationId,
  incidentId,
  clusterId,
  target,
}: {
  investigationId: string;
  incidentId: string;
  clusterId: string;
  /** Where the rules' own fix goes. Null: they offer none, and only a fix made another way (a
   * proposal from an AI tool) is shown here. */
  target: { kind: string; namespace: string; name: string } | null;
}) {
  const me = useMe();
  const access = useAccess();
  const [reviewing, setReviewing] = useState(false);
  const key = ["fixes", investigationId, incidentId];
  const offer = useQuery({
    queryKey: key,
    queryFn: () => api.fixOffer(investigationId, incidentId),
    refetchInterval: (q) => (q.state.data?.fixes.some(busy) ? POLL_MS : false),
  });
  if (!offer.data) return null;
  const latest = offer.data.fixes[0];
  const namespace = target?.namespace ?? latest?.namespace;
  if (!namespace) return null;
  const canFix = access.can("fix", clusterId, namespace);
  const open = offer.data.available && (!latest || latest.status === "failed" || latest.status === "undone");
  const where = target ? `${target.kind} ${target.name} in ${target.namespace}` : `${latest.target} in ${namespace}`;

  return (
    <>
      {latest && <FixStatus fix={latest} offer={offer.data} canFix={canFix} where={where} queryKey={key} />}
      {open && canFix && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <button type="button" className={secondaryButton} onClick={() => setReviewing(true)}>
            Review Fix
          </button>
          <span className="text-sm text-muted">See the exact change, then apply it from here</span>
        </div>
      )}
      {open && !canFix && me.data?.role === "admin" && (
        <p className="text-sm text-muted">
          KubeiQ can apply this for you when{" "}
          <Link href="/settings#changes" className="font-medium text-accent hover:underline">
            Cluster Changes
          </Link>{" "}
          is on
        </p>
      )}
      {reviewing && (
        <ReviewDialog
          investigationId={investigationId}
          incidentId={incidentId}
          offer={offer.data}
          where={where}
          queryKey={key}
          onClose={() => setReviewing(false)}
        />
      )}
    </>
  );
}

function ReviewDialog({
  investigationId,
  incidentId,
  offer,
  where,
  queryKey,
  onClose,
}: {
  investigationId: string;
  incidentId: string;
  offer: FixOffer;
  where: string;
  queryKey: string[];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [value, setValue] = useState(offer.ask?.value ?? "");
  const [asked, setAsked] = useState<string | null>(null); // the value under review
  const [typed, setTyped] = useState("");
  const ready = !offer.ask || asked !== null;
  // A review is made for one look at it: never kept, never refreshed behind the reader's back.
  const review = useQuery({
    queryKey: ["fix-review", investigationId, incidentId],
    queryFn: () => api.reviewFix(investigationId, incidentId, asked ?? undefined),
    enabled: ready,
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });
  const apply = useMutation({
    mutationFn: () => api.applyFix(review.data!.id, offer.confirm_name ? typed.trim() : undefined),
    onSuccess: () => {
      toast("Applied. Checking whether it worked");
      onClose();
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey });
      queryClient.invalidateQueries({ queryKey: ["manager"] });
    },
  });
  const name = review.data?.confirm_name ?? null;
  const again = () => {
    apply.reset();
    review.refetch();
  };
  const submitValue = (e: FormEvent) => {
    e.preventDefault();
    if (value.trim()) setAsked(value);
  };
  const loading = ready && review.isFetching;

  return (
    <Modal title="Review Fix" description={<span className="break-words">{where}</span>} onClose={() => !apply.isPending && onClose()} wide>
      <div className="flex flex-col gap-4 p-5">
        {!ready && offer.ask && (
          <form onSubmit={submitValue} className="flex flex-col gap-4">
            <Field label={offer.ask.label} hint={offer.ask.hint}>
              <input
                className={`${input} font-mono`}
                type={offer.ask.secret ? "password" : "text"}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                value={value}
                onChange={(e) => setValue(e.target.value)}
              />
            </Field>
            <Actions onCancel={onClose}>
              <button type="submit" className={primaryButton} disabled={!value.trim()}>
                Review Change
              </button>
            </Actions>
          </form>
        )}

        {loading && (
          <div role="status" aria-label="Asking the cluster">
            <SkeletonRows rows={6} />
          </div>
        )}

        {ready && !loading && review.error && (
          <>
            <p role="alert" className="break-words text-sm text-danger">
              {review.error.message}
            </p>
            <Actions onCancel={onClose}>
              {offer.ask && (
                <button type="button" className={secondaryButton} onClick={() => setAsked(null)}>
                  Change the Value
                </button>
              )}
              <button type="button" className={primaryButton} onClick={again}>
                Try Again
              </button>
            </Actions>
          </>
        )}

        {ready && !loading && !review.error && review.data && (
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!apply.isPending) apply.mutate();
            }}
          >
            <div className="flex flex-col gap-1">
              <p className="break-words font-medium">{review.data.summary}</p>
              <p className="text-sm text-muted">The cluster tried this change without saving it. Nothing has changed yet</p>
            </div>
            {review.data.owners.map((owner) => (
              <p key={owner.text} className="break-words rounded-lg bg-warning-soft px-3 py-2 text-sm text-fg">
                {owner.text}
              </p>
            ))}
            <Diff before={review.data.before} after={review.data.after} />
            {review.data.warnings.map((warning) => (
              <p key={warning} className="text-sm text-muted">
                {warning}
              </p>
            ))}
            {name && <ProductionName name={name} typed={typed} onTyped={setTyped} />}
            {apply.error && (
              <p role="alert" className="break-words text-sm text-danger">
                {apply.error.message}
              </p>
            )}
            <Actions onCancel={onClose} disabled={apply.isPending} note="Recorded in the activity log">
              {apply.error ? (
                <button type="button" className={primaryButton} onClick={again}>
                  Review Again
                </button>
              ) : (
                <button type="submit" className={primaryButton} disabled={apply.isPending || (name !== null && typed.trim() !== name)}>
                  {apply.isPending ? "Applying" : "Apply Fix"}
                </button>
              )}
            </Actions>
          </form>
        )}
      </div>
    </Modal>
  );
}

export function ProductionName({ name, typed, onTyped }: { name: string; typed: string; onTyped: (value: string) => void }) {
  return (
    <label className="flex flex-col gap-1.5 rounded-lg bg-danger-soft p-3 text-sm">
      <span className="text-fg">
        This is a production cluster. Type <span className="font-mono">{name}</span> to continue
      </span>
      <input className={input} value={typed} onChange={(e) => onTyped(e.target.value)} spellCheck={false} autoCapitalize="none" autoComplete="off" aria-label="Cluster name" />
    </label>
  );
}

export function Actions({ onCancel, disabled = false, note, children }: { onCancel: () => void; disabled?: boolean; note?: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-end gap-2">
      {note && <span className="mr-auto text-[13px] text-subtle">{note}</span>}
      <button type="button" className={secondaryButton} onClick={onCancel} disabled={disabled}>
        Cancel
      </button>
      {children}
    </div>
  );
}

type Outcome = { tone: "critical" | "warning" | "info" | "healthy" | null; title: string; text: string | null };

/** What happened, in plain words. A tone of null means it is still going on. */
function outcome(fix: Fix): Outcome {
  if (fix.status === "applying") return { tone: null, title: "Applying", text: null };
  if (fix.status === "undoing") return { tone: null, title: "Undoing", text: null };
  if (fix.status === "undone") return { tone: "info", title: "Undone: the previous values are back", text: null };
  if (fix.status === "failed") return { tone: "warning", title: "The fix was not applied", text: fix.detail };
  if (fix.status === "unknown") return { tone: "warning", title: "Not known whether the fix was applied", text: fix.detail };
  const text = [fix.verdict_detail, fix.detail].filter(Boolean).join(". ") || null;
  switch (fix.verdict) {
    case "checking":
      return { tone: null, title: "Applied. Checking whether it worked", text: fix.detail };
    case "fixed":
      return { tone: "healthy", title: "Fixed: the problem is gone", text: text ?? "KubeiQ ran the same checks again and they no longer find it" };
    case "failing":
      return { tone: "critical", title: "The problem is still there", text };
    case "other":
      return { tone: "warning", title: "Applied, but something is still wrong", text };
    default:
      return { tone: "info", title: "Applied. Not known yet whether it worked", text };
  }
}

function FixStatus({ fix, offer, canFix, where, queryKey }: { fix: Fix; offer: FixOffer; canFix: boolean; where: string; queryKey: string[] }) {
  const queryClient = useQueryClient();
  const [undoing, setUndoing] = useState(false);
  const refresh = () => queryClient.invalidateQueries({ queryKey });
  const check = useMutation({ mutationFn: () => api.checkFix(fix.id), onSettled: refresh });
  const { tone, title, text } = outcome(fix);
  const canCheck = fix.status === "unknown" || (fix.status === "applied" && fix.verdict !== "checking" && fix.verdict !== "fixed" && fix.can_undo);
  return (
    <section aria-label="Applied fix" className="flex flex-col gap-3 rounded-lg border border-border p-4">
      <div role="status" className="flex items-start gap-3">
        <span className="flex h-6 items-center">{tone ? <Dot tone={tone} label="" /> : <Spinner />}</span>
        <div className="flex min-w-0 flex-col gap-1">
          <p className="font-semibold">{title}</p>
          {text && <p className="break-words text-sm text-muted">{text}</p>}
          <p className="break-words text-sm text-subtle">
            {fix.summary}. {fix.undone_at ? `Undone by ${fix.undone_by}` : `By ${fix.username}`}{" "}
            <TimeAgo value={fix.undone_at ?? fix.applied_at} />
          </p>
        </div>
      </div>
      {check.error && <p className="text-sm text-danger">{check.error.message}</p>}
      {(canCheck || (fix.can_undo && canFix)) && (
        <div className="flex flex-wrap gap-2 pl-5">
          {canCheck && (
            <button type="button" className={secondaryButton} disabled={check.isPending} onClick={() => check.mutate()}>
              Check Again
            </button>
          )}
          {fix.can_undo && canFix && (
            <button type="button" className={secondaryButton} onClick={() => setUndoing(true)}>
              Undo
            </button>
          )}
        </div>
      )}
      {undoing && <UndoDialog fix={fix} name={offer.confirm_name} where={where} onClose={() => setUndoing(false)} onSettled={refresh} />}
    </section>
  );
}

function UndoDialog({ fix, name, where, onClose, onSettled }: { fix: Fix; name: string | null; where: string; onClose: () => void; onSettled: () => void }) {
  const toast = useToast();
  const [typed, setTyped] = useState("");
  const undo = useMutation({
    mutationFn: () => api.undoFix(fix.id, name ? typed.trim() : undefined),
    onSuccess: () => {
      toast("The previous values are back");
      onClose();
    },
    onSettled,
  });
  return (
    <Modal title="Undo This Fix?" description={<span className="break-words">{where}</span>} onClose={() => !undo.isPending && onClose()}>
      <form
        className="flex flex-col gap-4 p-5"
        onSubmit={(e) => {
          e.preventDefault();
          if (!undo.isPending) undo.mutate();
        }}
      >
        <div className="flex flex-col gap-1">
          <p className="break-words font-medium">{fix.summary}</p>
          <p className="text-sm text-muted">Undo puts the previous values back. If someone changed them since, nothing happens</p>
        </div>
        {name && <ProductionName name={name} typed={typed} onTyped={setTyped} />}
        {undo.error && (
          <p role="alert" className="break-words text-sm text-danger">
            {undo.error.message}
          </p>
        )}
        <Actions onCancel={onClose} disabled={undo.isPending}>
          <button type="submit" className={primaryButton} disabled={undo.isPending || (name !== null && typed.trim() !== name)}>
            {undo.isPending ? "Undoing" : "Undo Fix"}
          </button>
        </Actions>
      </form>
    </Modal>
  );
}
