"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useId, useState } from "react";

import { managerHref } from "@/components/doctor/resource-links";
import { primaryButton, secondaryButton, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { useClusterName } from "@/hooks/use-cluster-name";
import { api, type Episode, type MemoryStep, type Recall } from "@/lib/api";

const MAX_NOTE = 500;

function Step({ step, clusterId }: { step: MemoryStep; clusterId: string }) {
  const href = managerHref(clusterId, step.ref);
  const name = step.ref.split("/").at(-1);
  const who = step.by ? `by ${step.by} in KubeiQ` : step.via ? `with ${step.via}` : null;
  return (
    <li className="flex flex-wrap items-baseline gap-x-2 text-sm">
      <span className="min-w-0 break-words text-muted">{step.title}</span>
      {href ? (
        <Link href={href} className="font-mono text-xs text-accent hover:underline">
          {name}
        </Link>
      ) : (
        <span className="font-mono text-xs text-subtle">{name}</span>
      )}
      <span className="text-[13px] text-subtle">
        <TimeAgo value={step.at} />
        {who && ` · ${who}`}
      </span>
    </li>
  );
}

/** What somebody wrote down about how it ended. Plain text: people type it, so nothing in it is
 * turned into markup or links. */
function Note({ episode }: { episode: Episode }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const id = useId();
  // The saved answer, until the lists around it have loaded again.
  const [saved, setSaved] = useState<Episode | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const { note, note_by, note_at } = saved ?? episode;
  const save = useMutation({
    mutationFn: (text: string) => api.saveNote(episode.id, text),
    onSuccess: (next) => {
      setSaved(next);
      setDraft(null);
      toast(next.note ? "Note saved" : "Note removed");
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
      void queryClient.invalidateQueries({ queryKey: ["investigation"] });
    },
    onError: (e) => toast.error((e as Error).message),
  });

  if (draft !== null) {
    return (
      <form
        className="mt-1 flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate(draft);
        }}
      >
        <label htmlFor={id} className="text-[13px] font-medium text-fg">
          Note for the next time
        </label>
        <textarea
          id={id}
          autoFocus
          rows={3}
          maxLength={MAX_NOTE}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          className="w-full rounded-lg border border-control bg-bg px-3 py-2 text-sm text-fg placeholder:text-subtle focus:border-accent"
        />
        <p className="text-[13px] text-subtle">
          Shown to everyone who may read this namespace. Leave out passwords and keys
        </p>
        <div className="flex gap-2">
          <button type="submit" className={primaryButton} disabled={save.isPending || draft.trim() === (note ?? "")}>
            Save Note
          </button>
          <button type="button" className={secondaryButton} onClick={() => setDraft(null)}>
            Cancel
          </button>
        </div>
      </form>
    );
  }
  if (!note && !episode.can_edit) return null;
  return (
    <div className="flex flex-col items-start gap-1">
      {note && (
        <p className="text-sm text-fg">
          <span className="text-subtle">Note{note_by && ` from ${note_by}`}: </span>
          <span className="whitespace-pre-wrap [overflow-wrap:anywhere]">{note}</span>{" "}
          <TimeAgo value={note_at} className="text-[13px] text-subtle" />
        </p>
      )}
      {episode.can_edit && (
        <button type="button" onClick={() => setDraft(note ?? "")} className={textAction}>
          {note ? "Edit Note" : "Add Note"}
        </button>
      )}
    </div>
  );
}

/** How one time of a problem ended, with what was changed and the note on it. */
export function Ending({ episode, showSummary = true }: { episode: Episode; showSummary?: boolean }) {
  return (
    <div className="flex flex-col gap-1.5">
      {showSummary && (
        <p className="min-w-0 break-words text-sm text-fg">
          {episode.summary}{" "}
          <TimeAgo value={episode.resolved_at} className="text-[13px] text-subtle" />
          {episode.came_back && <span className="text-[13px] text-warning"> · came back within the hour</span>}
        </p>
      )}
      {episode.steps.length > 0 && (
        <ul className="flex flex-col gap-1">
          {episode.steps.map((step, i) => (
            <Step key={`${step.ref}:${step.at}:${i}`} step={step} clusterId={episode.cluster_id} />
          ))}
        </ul>
      )}
      <Note key={episode.id} episode={episode} />
    </div>
  );
}

/**
 * Earlier times of the same problem: one sentence, with how each one ended folded under it. The
 * same problem somewhere else is a weaker hint and says where it comes from. Renders nothing the
 * first time a problem is seen.
 */
export function SeenBefore({ memory, className = "" }: { memory: Recall | null | undefined; className?: string }) {
  const nameOf = useClusterName();
  if (!memory || (!memory.text && memory.elsewhere.length === 0)) return null;
  return (
    <details className={`group rounded-lg border border-border bg-bg ${className}`}>
      <summary className="flex cursor-pointer select-none items-baseline gap-2 rounded-lg px-4 py-2.5 text-sm text-fg">
        <span aria-hidden="true" className="text-subtle transition-transform group-open:rotate-90">
          ›
        </span>
        <span className={`min-w-0 break-words ${memory.text ? "" : "text-muted"}`}>
          {memory.text ?? memory.elsewhere[0].text}
        </span>
      </summary>
      <div className="flex flex-col gap-4 border-t border-border px-4 py-4">
        {memory.episodes.length > 0 && (
          <ul className="flex flex-col gap-4">
            {memory.episodes.map((episode) => (
              <li key={episode.id}>
                <Ending episode={episode} />
              </li>
            ))}
          </ul>
        )}
        {memory.elsewhere.map(({ text, episode }) => (
          <div key={episode.id} className="flex flex-col gap-1.5">
            <h5 className="text-xs font-semibold uppercase tracking-wide text-subtle">
              Elsewhere, {episode.namespace ? `${episode.namespace} on ` : ""}
              {nameOf(episode.cluster_id)}
            </h5>
            {memory.text && <p className="text-sm text-muted">{text}</p>}
            <Ending episode={episode} showSummary={false} />
          </div>
        ))}
        <p className="text-[13px] text-subtle">
          A hint from earlier times. Check that the cause is the same before you do it again
        </p>
      </div>
    </details>
  );
}
