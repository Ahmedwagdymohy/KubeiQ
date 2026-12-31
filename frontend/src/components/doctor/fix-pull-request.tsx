"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Modal } from "@/components/dialog";
import { Actions } from "@/components/doctor/apply-fix";
import { StatusPill } from "@/components/manager/columns";
import { Field, input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { Preview, TimeAgo } from "@/components/ui";
import { pullApi, pullMark, pullWord, type OpenedPull, type PullOffer } from "@/lib/git";

const title = (text: string) => text.replace(/\b\w/g, (c) => c.toUpperCase());
const STATE: Record<OpenedPull["state"], { label: string; tone: "ok" | "warning" | "done" }> = {
  open: { label: "Waiting for review", tone: "warning" },
  merged: { label: "Merged", tone: "ok" },
  closed: { label: "Closed without merging", tone: "done" },
};

/**
 * For a workload that Git delivers: the fix as a pull request in its repository. Shows the ones
 * already opened; offers a new one to people who may fix this namespace, when an admin allowed
 * pull requests on the connection. KubeiQ opens it and never merges it.
 */
export function FixPullRequest({ investigationId, incidentId, where }: { investigationId: string; incidentId: string; where: string }) {
  const [reviewing, setReviewing] = useState(false);
  const key = ["fix-pulls", investigationId, incidentId];
  const offer = useQuery({ queryKey: key, queryFn: () => pullApi.offer(investigationId, incidentId), retry: false });
  const data = offer.data;
  if (!data) return null;
  const waiting = data.pulls.some((p) => p.state === "open");
  const word = pullWord(data.provider);
  if (!data.available && !data.reason && data.pulls.length === 0) return null;
  return (
    <>
      {data.pulls.length > 0 && (
        <ul aria-label="Pull requests opened for this issue" className="flex flex-col gap-2">
          {data.pulls.map((pull) => (
            <li key={pull.id} className="flex flex-col gap-1 rounded-lg border border-border p-4 text-sm">
              <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <a href={pull.url} target="_blank" rel="noreferrer" className="font-semibold text-accent hover:underline">
                  {title(pullWord(pull.provider))} {pullMark(pull.provider)}
                  {pull.number}
                </a>
                <StatusPill text={STATE[pull.state].label} tone={STATE[pull.state].tone} />
              </span>
              <span className="break-words text-muted">{pull.summary}</span>
              <span className="text-[13px] text-subtle">
                {pull.repo} · by {pull.username} <TimeAgo value={pull.created_at} />
                {pull.state === "open" && ". The fix reaches the cluster after it is merged and synced"}
              </span>
            </li>
          ))}
        </ul>
      )}
      {data.available && !waiting && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <button type="button" className={primaryButton} onClick={() => setReviewing(true)}>
            Open {title(word)}
          </button>
          <Preview untried="with GitHub or GitLab themselves, only with a stand-in" />
          <span className="text-sm text-muted">Proposes the fix in {data.repo}. You review the change first, and KubeiQ never merges it</span>
        </div>
      )}
      {!data.available && data.reason && data.pulls.length === 0 && <p className="text-sm text-muted">{data.reason}</p>}
      {reviewing && <ProposalDialog investigationId={investigationId} incidentId={incidentId} offer={data} where={where} queryKey={key} onClose={() => setReviewing(false)} />}
    </>
  );
}

function ProposalDialog({
  investigationId,
  incidentId,
  offer,
  where,
  queryKey,
  onClose,
}: {
  investigationId: string;
  incidentId: string;
  offer: PullOffer;
  where: string;
  queryKey: string[];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [value, setValue] = useState(offer.ask?.value ?? "");
  const [asked, setAsked] = useState<string | null>(null);
  const ready = !offer.ask || asked !== null;
  const word = pullWord(offer.provider);
  // Made for one look: what is opened is what was shown, or nothing.
  const proposal = useQuery({
    queryKey: ["fix-pull-preview", investigationId, incidentId],
    queryFn: () => pullApi.preview(investigationId, incidentId, asked ?? undefined),
    enabled: ready,
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });
  const open = useMutation({
    mutationFn: () => pullApi.open(investigationId, incidentId, proposal.data!.digest, asked ?? undefined),
    onSuccess: (pull) => {
      toast(`${title(word)} ${pullMark(pull.provider)}${pull.number} opened`);
      onClose();
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey }),
  });
  const again = () => {
    open.reset();
    proposal.refetch();
  };
  const submitValue = (e: FormEvent) => {
    e.preventDefault();
    if (value.trim()) setAsked(value);
  };
  const loading = ready && proposal.isFetching;
  const data = proposal.data;

  return (
    <Modal title={`Open ${title(word)}`} description={<span className="break-words">{where}</span>} onClose={() => !open.isPending && onClose()} wide>
      <div className="flex flex-col gap-4 p-5">
        {!ready && offer.ask && (
          <form onSubmit={submitValue} className="flex flex-col gap-4">
            <Field label={offer.ask.label} hint={offer.ask.hint}>
              <input className={`${input} font-mono`} autoComplete="off" autoCapitalize="none" spellCheck={false} value={value} onChange={(e) => setValue(e.target.value)} />
            </Field>
            <Actions onCancel={onClose}>
              <button type="submit" className={primaryButton} disabled={!value.trim()}>
                Review Change
              </button>
            </Actions>
          </form>
        )}

        {loading && (
          <div role="status" aria-label="Reading the repository">
            <SkeletonRows rows={6} />
          </div>
        )}

        {ready && !loading && proposal.error && (
          <>
            <p role="alert" className="break-words text-sm text-danger">
              {proposal.error.message}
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

        {ready && !loading && !proposal.error && data && (
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!open.isPending) open.mutate();
            }}
          >
            <div className="flex flex-col gap-1">
              <p className="break-words font-medium">{data.summary}</p>
              <p className="break-words text-sm text-muted">
                In {data.repo}, proposed to <span className="font-mono">{data.base}</span>. Delivered by the {data.app}. Nothing has been written yet
              </p>
            </div>
            <UnifiedDiff text={data.diff} />
            {data.warnings.map((warning) => (
              <p key={warning} className="break-words rounded-lg bg-warning-soft px-3 py-2 text-sm text-fg">
                {warning}
              </p>
            ))}
            <section className="flex flex-col gap-2">
              <h3 className="text-sm font-medium">What the {word} will say</h3>
              <div className="flex flex-col gap-2 rounded-lg border border-border p-3 text-sm">
                <p className="break-words font-medium">{data.title}</p>
                <pre className="max-h-[30vh] overflow-auto whitespace-pre-wrap break-words font-sans text-muted">{data.body}</pre>
              </div>
            </section>
            {open.error && (
              <p role="alert" className="break-words text-sm text-danger">
                {open.error.message}
              </p>
            )}
            <Actions onCancel={onClose} disabled={open.isPending} note="KubeiQ does not merge it. Recorded in the activity log">
              {open.error ? (
                <button type="button" className={primaryButton} onClick={again}>
                  Review Again
                </button>
              ) : (
                <button type="submit" className={primaryButton} disabled={open.isPending}>
                  {open.isPending ? "Opening" : `Open ${title(word)}`}
                </button>
              )}
            </Actions>
          </form>
        )}
      </div>
    </Modal>
  );
}

/** A unified diff as the repository will show it. */
function UnifiedDiff({ text }: { text: string }) {
  const lines = text.split("\n").filter((line) => !line.startsWith("--- ") && !line.startsWith("+++ "));
  return (
    <pre className="max-h-[50vh] overflow-auto rounded-lg bg-terminal py-3 font-mono text-xs leading-5 text-terminal-fg">
      {lines.map((line, i) => {
        if (line.startsWith("@@")) return i === 0 ? null : <div key={i} className="px-4 text-terminal-fg/40">⋯</div>;
        const kind = line[0] === "+" ? "add" : line[0] === "-" ? "del" : "same";
        return (
          <div key={i} className={`px-4 ${kind === "add" ? "bg-healthy/20" : kind === "del" ? "bg-danger/25" : ""}`}>
            <span className="mr-2 select-none text-terminal-fg/50">{kind === "add" ? "+" : kind === "del" ? "-" : " "}</span>
            {line.slice(1)}
          </div>
        );
      })}
    </pre>
  );
}
