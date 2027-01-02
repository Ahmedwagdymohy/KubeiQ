"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Actions, ProductionName } from "@/components/doctor/apply-fix";
import { Modal, useConfirm } from "@/components/dialog";
import { Diff } from "@/components/diff";
import { primaryButton, secondaryButton, textAction } from "@/components/settings/fields";
import { SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { mcp, type Proposal } from "@/lib/mcp";

/**
 * Changes an AI tool proposed for this incident (ADR 0054). Nothing here was applied: a person
 * reviews the exact change, tried by the cluster without saving it, and applies or rejects it.
 * The reason is the tool's own text and is shown as such.
 */
export function Proposals({ investigationId, incidentId }: { investigationId: string; incidentId: string }) {
  const key = ["proposals", investigationId, incidentId];
  const proposals = useQuery({
    queryKey: key,
    queryFn: () => mcp.proposals({ investigation_id: investigationId, incident_id: incidentId, status: "open" }),
  });
  const [reviewing, setReviewing] = useState<Proposal | null>(null);
  if (!proposals.data?.length) return null;
  return (
    <section aria-label="Proposed changes" className="flex flex-col gap-3">
      {proposals.data.map((proposal) => (
        <ProposalCard key={proposal.id} proposal={proposal} queryKey={key} onReview={() => setReviewing(proposal)} />
      ))}
      {reviewing && (
        <ProposalReview proposal={reviewing} fixesKey={["fixes", investigationId, incidentId]} queryKey={key} onClose={() => setReviewing(null)} />
      )}
    </section>
  );
}

function ProposalCard({ proposal, queryKey, onReview }: { proposal: Proposal; queryKey: string[]; onReview: () => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const reject = useMutation({
    mutationFn: () => mcp.rejectProposal(proposal.id),
    onSuccess: () => toast("Proposal rejected"),
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey }),
  });
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border p-4">
      <div className="flex min-w-0 flex-col gap-1">
        <p className="text-sm font-medium text-muted">Proposed by an AI tool</p>
        <p className="break-words font-semibold">{proposal.summary}</p>
        <p className="break-words text-sm text-subtle">
          <span className="font-mono text-[13px]">{proposal.target}</span> in {proposal.namespace}. Sent through {proposal.via} by {proposal.username}{" "}
          <TimeAgo value={proposal.created_at} />. Nothing has changed
        </p>
      </div>
      {proposal.reason && (
        <blockquote className="break-words border-l-2 border-border pl-3 text-sm text-muted">
          <span className="block text-[13px] text-subtle">The tool&apos;s reason, not checked by KubeiQ</span>
          {proposal.reason}
        </blockquote>
      )}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {proposal.can_decide && (
          <button type="button" className={secondaryButton} onClick={onReview}>
            Review Change
          </button>
        )}
        <button
          type="button"
          className={textAction}
          disabled={reject.isPending}
          onClick={async () => {
            if (await confirm({ title: "Reject this proposal?", text: "It is closed without changing anything. The tool can propose again.", action: "Reject" }))
              reject.mutate();
          }}
        >
          Reject
        </button>
        {!proposal.can_decide && <span className="text-sm text-muted">Someone who may apply fixes here can review it</span>}
      </div>
    </div>
  );
}

function ProposalReview({ proposal, queryKey, fixesKey, onClose }: { proposal: Proposal; queryKey: string[]; fixesKey: string[]; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [typed, setTyped] = useState("");
  // A review is made for one look at it: never kept, never refreshed behind the reader's back.
  const review = useQuery({
    queryKey: ["proposal-review", proposal.id],
    queryFn: () => mcp.reviewProposal(proposal.id),
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });
  const name = review.data?.confirm_name ?? null;
  const apply = useMutation({
    mutationFn: () => mcp.applyProposal(proposal.id, name ? typed.trim() : undefined),
    onSuccess: () => {
      toast("Applied. Checking whether it worked");
      onClose();
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey });
      queryClient.invalidateQueries({ queryKey: fixesKey });
      queryClient.invalidateQueries({ queryKey: ["manager"] });
    },
  });
  const again = () => {
    apply.reset();
    review.refetch();
  };
  return (
    <Modal
      title="Review Proposed Change"
      description={<span className="break-words">{`${proposal.target} in ${proposal.namespace}`}</span>}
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
            <Actions onCancel={onClose}>
              <button type="button" className={primaryButton} onClick={again}>
                Try Again
              </button>
            </Actions>
          </>
        )}
        {!review.isFetching && !review.error && review.data && (
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!apply.isPending) apply.mutate();
            }}
          >
            <div className="flex flex-col gap-1">
              <p className="break-words font-medium">{review.data.summary}</p>
              <p className="text-sm text-muted">
                An AI tool proposed this, not KubeiQ&apos;s rules. The cluster tried it without saving it. Nothing has changed yet
              </p>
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
                  {apply.isPending ? "Applying" : "Apply Change"}
                </button>
              )}
            </Actions>
          </form>
        )}
      </div>
    </Modal>
  );
}
