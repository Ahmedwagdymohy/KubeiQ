"use client";


import { managerHref } from "@/components/doctor/resource-links";
import { ProductLink } from "@/components/shared/product-link";
import { Terminal, TimeAgo } from "@/components/ui";
import type { Change, ChangeDetail, ChangeSource } from "@/lib/api";
import { exactTime } from "@/lib/time";

const KIND_LABEL: Record<Change["kind"], string> = {
  rollout: "Rollout",
  restart: "Restart",
  config: "Config",
  scale: "Scale",
  node: "Node",
};

function gapText(seconds: number): string {
  if (seconds < 60) return "less than a minute";
  const [size, word] = seconds >= 86_400 ? [86_400, "day"] : seconds >= 3600 ? [3600, "hour"] : [60, "minute"];
  const count = Math.floor(seconds / size);
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

function clock(value: string): string {
  return new Date(value).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** When it happened: against the start of the incident when known, never more exact than it is. */
function When({ change }: { change: Change }) {
  if (change.since) {
    return (
      <span title={`${exactTime(change.since)} to ${exactTime(change.at)}`}>
        Between {clock(change.since)} and {clock(change.at)}
      </span>
    );
  }
  if (change.gap_seconds === null) return <TimeAgo value={change.at} />;
  const gap = gapText(change.gap_seconds);
  return (
    <time dateTime={change.at} title={exactTime(change.at)}>
      {gap[0].toUpperCase() + gap.slice(1)} before it started
    </time>
  );
}

/** "Synced by Argo CD from commit abc1234", with the commit and pull request when they are known. */
function Source({ source }: { source: ChangeSource }) {
  const short = source.commit ? source.commit.slice(0, 7) : source.revision;
  const what = source.commit ? "commit" : "version";
  const revision = short ? (
    source.commit_url ? (
      <a href={source.commit_url} target="_blank" rel="noreferrer" className="font-mono text-accent hover:underline">
        {short}
      </a>
    ) : (
      <span className="font-mono text-fg/90">{short}</span>
    )
  ) : null;
  return (
    <div className="flex flex-col gap-0.5 text-[13px] text-muted">
      <p>
        {source.exact ? `Synced by ${source.tool}` : `Delivered by ${source.tool}`} ({source.app})
        {revision && (
          <>
            {source.exact ? ` from ${what} ` : `, now at ${what} `}
            {revision}
          </>
        )}
      </p>
      {source.commit_title && (
        <p className="break-words text-fg/90">
          {source.commit_title}
          {source.commit_author && <span className="text-subtle"> · {source.commit_author}</span>}
        </p>
      )}
      {source.pull_url && source.pull_number !== null && (
        <p className="break-words">
          <a href={source.pull_url} target="_blank" rel="noreferrer" className="text-accent hover:underline">
            {source.pull_url.includes("/-/merge_requests/") ? `Merge request !${source.pull_number}` : `Pull request #${source.pull_number}`}
          </a>
          {source.pull_title && <span className="text-fg/90"> {source.pull_title}</span>}
        </p>
      )}
    </div>
  );
}

function Detail({ detail }: { detail: ChangeDetail }) {
  const { before, after } = detail;
  let value = detail.hidden ? `${detail.action}, value hidden` : detail.action;
  if (before && after) value = `${before} → ${after}`;
  else if (before || after) value = `${detail.action}: ${before ?? after}`;
  return (
    <li className="flex flex-wrap gap-x-2">
      <span className="text-muted">{detail.what}</span>
      <span className="min-w-0 break-words font-mono text-[13px] text-fg/90">{value}</span>
    </li>
  );
}

/** Whether the fields say more than the title already does. */
function worthListing(change: Change): boolean {
  return change.kind === "rollout" || (change.kind === "config" && change.details.length > 1);
}

/**
 * What changed before an incident started, most likely first, each with the command that undoes
 * it. Renders nothing when nothing was found: an empty box would only suggest a clean bill.
 */
export function WhatChanged({
  changes,
  clusterId,
  resolved = false,
  className = "",
}: {
  changes: Change[] | null | undefined;
  clusterId: string;
  /** The incident is over: keep the facts folded and leave out how to undo them. */
  resolved?: boolean;
  className?: string;
}) {
  if (!changes?.length) return null;
  const headline = changes[0].headline;
  const count = `${changes.length} ${changes.length === 1 ? "change" : "changes"} before it started`;
  return (
    <details
      open={Boolean(headline) && !resolved}
      className={`group rounded-lg border border-border bg-bg ${className}`}
    >
      <summary className="flex cursor-pointer select-none items-baseline gap-2 rounded-lg px-4 py-2.5 text-sm font-semibold text-fg">
        <span aria-hidden="true" className="text-subtle transition-transform group-open:rotate-90">
          ›
        </span>
        <span className="shrink-0">What Changed</span>
        <span className={`min-w-0 break-words font-normal ${headline ? "text-fg/90" : "text-subtle"}`}>
          {headline ?? count}
        </span>
      </summary>
      <div className="flex flex-col gap-4 border-t border-border px-4 py-4">
        <ul className="flex flex-col gap-5">
          {changes.map((change, i) => {
            const href = managerHref(clusterId, change.ref);
            const name = change.ref.split("/").at(-1);
            const meta = [
              change.by ? `by ${change.by} in KubeiQ` : change.via ? `with ${change.via}` : null,
              change.relation,
            ].filter(Boolean);
            return (
              <li key={`${change.ref}:${change.at}:${i}`} className="flex flex-col gap-1.5">
                <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
                  <span className="text-xs font-semibold uppercase tracking-wide text-subtle">
                    {KIND_LABEL[change.kind]}
                  </span>
                  <span className="min-w-0 break-words text-fg">{change.title}</span>
                  <ProductLink href={href} plain="font-mono text-xs text-subtle" className="font-mono text-xs text-accent hover:underline">
                    {name}
                  </ProductLink>
                </div>
                <p className="text-[13px] text-subtle">
                  <When change={change} />
                  {meta.map((part) => ` · ${part}`)}
                </p>
                {change.source && <Source source={change.source} />}
                {change.outside_git && (
                  <p className="text-[13px] text-warning">Made outside Git. The next sync may undo it, or the cluster now differs from the repository</p>
                )}
                {worthListing(change) && (
                  <ul className="flex flex-col gap-1 rounded-md border border-border bg-surface px-3 py-2 text-sm">
                    {change.details.map((detail) => (
                      <Detail key={`${detail.what}:${detail.action}`} detail={detail} />
                    ))}
                  </ul>
                )}
                {!resolved && change.rollback.length > 0 && (
                  <div className="mt-1 flex flex-col gap-1.5">
                    <h5 className="text-xs font-semibold uppercase tracking-wide text-subtle">
                      Undo This Change
                    </h5>
                    <Terminal commands={change.rollback} />
                    {change.rollback_note && (
                      <p className="text-[13px] text-subtle">{change.rollback_note}</p>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
        <p className="text-[13px] text-subtle">
          Ordered by how closely each one fits this problem. Coming first does not prove that it is the cause.
        </p>
      </div>
    </details>
  );
}
