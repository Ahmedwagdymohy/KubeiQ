"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, textAction } from "@/components/settings/fields";
import { RunbookText } from "@/components/shared/runbook-text";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { COMMON_PROBLEMS, MAX_RUNBOOK, runbooks, type Runbook, type RunbookInput } from "@/lib/runbooks";

const KEY = ["runbooks"];
const EXAMPLE = `## Check first

1. Was there a deploy in the last hour? Look at the rollout history.
2. Read the previous container log for the first error.

## Fix

Roll back when a deploy caused it:

\`\`\`sh
kubectl rollout undo deployment/<name> -n <namespace>
\`\`\`

## Who to tell

Post in #payments-oncall when it lasts longer than 10 minutes.`;

/** Settings › Runbooks: the team's own steps, shown beside the diagnosis they fit. */
export function RunbooksSection() {
  const list = useQuery({ queryKey: KEY, queryFn: runbooks.list });
  // "new", the runbook being edited, or null when the form is closed.
  const [editing, setEditing] = useState<Runbook | "new" | null>(null);
  return (
    <Section
      id="runbooks"
      title="Runbooks"
      description="Your team's own steps for a kind of problem. KubeiQ shows a runbook beside every diagnosis it fits and gives it to the AI model as guidance. The model only reads the cluster, whatever a runbook says"
    >
      <div className="flex flex-col gap-6">
        <QueryState query={list} rows={2} title="The runbooks did not load" />
        {list.data && list.data.length > 0 && (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {list.data.map((r) => (
              <Row key={r.id} runbook={r} onEdit={() => setEditing(r)} onRemoved={() => setEditing((e) => (e !== "new" && e?.id === r.id ? null : e))} />
            ))}
          </ul>
        )}
        {list.data && list.data.length === 0 && editing === null && (
          <p className="max-w-[65ch] text-sm text-muted">
            No runbooks yet. Write one for a problem you see often, such as CrashLoopBackOff, and the next report about it shows your steps.
          </p>
        )}
        {list.data && editing === null && (
          <button type="button" className={`${primaryButton} self-start`} onClick={() => setEditing("new")}>
            Add a Runbook
          </button>
        )}
        {editing !== null && <RunbookForm key={editing === "new" ? "new" : editing.id} runbook={editing === "new" ? null : editing} onDone={() => setEditing(null)} />}
      </div>
    </Section>
  );
}

function Row({ runbook, onEdit, onRemoved }: { runbook: Runbook; onEdit: () => void; onRemoved: () => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: () => runbooks.remove(runbook.id),
    onSuccess: () => {
      onRemoved();
      toast("Runbook removed");
    },
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  return (
    <li className="flex items-center gap-4 px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">{runbook.title}</p>
        <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
          <span className="truncate">
            {runbook.match_kind === "problem" ? "For the problem" : "For alerts with"} <span className="font-mono text-xs">{runbook.match_value}</span>
          </span>
          <span>
            Edited by {runbook.updated_by} <TimeAgo value={runbook.updated_at} />
          </span>
        </p>
      </div>
      <button type="button" className={textAction} aria-label={`Edit ${runbook.title}`} onClick={onEdit}>
        Edit
      </button>
      <button
        type="button"
        className={dangerAction}
        aria-label={`Remove ${runbook.title}`}
        disabled={remove.isPending}
        onClick={async () => {
          if (await confirm({ title: `Remove ${runbook.title}?`, text: "Reports stop showing it, old ones too", action: "Remove" })) remove.mutate();
        }}
      >
        Remove
      </button>
    </li>
  );
}

function RunbookForm({ runbook, onDone }: { runbook: Runbook | null; onDone: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const problems = useId();
  const [title, setTitle] = useState(runbook?.title ?? "");
  const [kind, setKind] = useState<RunbookInput["match_kind"]>(runbook?.match_kind ?? "problem");
  const [value, setValue] = useState(runbook?.match_value ?? "");
  const [body, setBody] = useState(runbook?.body ?? "");
  const [preview, setPreview] = useState(false);
  const save = useMutation({
    mutationFn: () => {
      const input: RunbookInput = { title, match_kind: kind, match_value: value.trim(), body };
      return runbook ? runbooks.save(runbook.id, input) : runbooks.add(input);
    },
    onSuccess: (saved) => {
      toast(`Saved ${saved.title}`);
      queryClient.invalidateQueries({ queryKey: KEY });
      queryClient.invalidateQueries({ queryKey: ["investigation"] });
      onDone();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const tab = (on: boolean) => `h-8 rounded-md px-3 text-sm font-medium ${on ? "bg-surface-2 text-fg" : "text-muted hover:text-fg"}`;
  return (
    <form onSubmit={submit} className="flex max-w-2xl flex-col gap-4" autoComplete="off">
      <h2 className="font-semibold">{runbook ? `Edit ${runbook.title}` : "Add a Runbook"}</h2>
      <Field label="Title">
        <input className={input} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Payment service crash loops" required maxLength={120} />
      </Field>
      <div className="grid gap-4 sm:grid-cols-[200px_minmax(0,1fr)]">
        <Field label="Show it for">
          <select
            className={input}
            value={kind}
            onChange={(e) => {
              setKind(e.target.value as RunbookInput["match_kind"]);
              setValue("");
            }}
          >
            <option value="problem">A kind of problem</option>
            <option value="label">An alert label</option>
          </select>
        </Field>
        {kind === "problem" ? (
          <Field label="Problem" hint="As reports name it, in one word. Detector packs add their own names">
            <input className={input} value={value} onChange={(e) => setValue(e.target.value)} placeholder="CrashLoopBackOff" list={problems} required maxLength={64} spellCheck={false} />
            <datalist id={problems}>
              {COMMON_PROBLEMS.map((p) => (
                <option key={p} value={p} />
              ))}
            </datalist>
          </Field>
        ) : (
          <Field label="Label" hint="A label of the alert that starts the investigation, as name=value">
            <input className={input} value={value} onChange={(e) => setValue(e.target.value)} placeholder="alertname=HighLatency" required maxLength={264} spellCheck={false} />
          </Field>
        )}
      </div>
      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between gap-3">
          <span className="text-sm font-medium">Steps</span>
          <div role="tablist" aria-label="Steps" className="flex gap-1 rounded-lg border border-border p-0.5">
            <button type="button" role="tab" aria-selected={!preview} className={tab(!preview)} onClick={() => setPreview(false)}>
              Write
            </button>
            <button type="button" role="tab" aria-selected={preview} className={tab(preview)} onClick={() => setPreview(true)}>
              Preview
            </button>
          </div>
        </div>
        {preview ? (
          <div className="min-h-64 rounded-lg border border-border bg-surface px-4 py-3.5">
            {body.trim() ? <RunbookText body={body} /> : <p className="text-sm text-subtle">Nothing written yet</p>}
          </div>
        ) : (
          <textarea
            aria-label="Steps"
            className="min-h-64 w-full rounded-lg border border-control bg-bg px-3 py-2.5 font-mono text-[13px] leading-relaxed text-fg transition-colors placeholder:text-subtle focus:border-accent"
            value={body}
            onChange={(e) => setBody(e.target.value)}
            placeholder={EXAMPLE}
            required
            maxLength={MAX_RUNBOOK}
            spellCheck
          />
        )}
        <p className="text-[13px] text-subtle">
          Markdown: headings, lists, links and code. Do not put passwords or tokens in a runbook: everyone signed in can read it.
        </p>
      </div>
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      )}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Saving" : "Save"}
        </button>
        <button type="button" className={secondaryButton} onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}
