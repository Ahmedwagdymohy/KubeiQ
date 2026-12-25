"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import { AnswerText } from "@/components/doctor/answer-text";
import { Dialog } from "@/components/dialog";
import { ChevronDownIcon, CloseIcon, SparkleIcon } from "@/components/icons";
import { AnsweredBy } from "@/components/shared/answered-by";
import { ErrorState, SkeletonRows } from "@/components/states";
import { Dot, Spinner, TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, askIncident, type ChatMessage, type ChatThread, type Diagnosis } from "@/lib/api";

const SUGGESTIONS = [
  "Why is this happening now?",
  "What else could this affect?",
  "How do I confirm the fix worked?",
];

const shortName = (workload: string) => workload.split("/").at(-1) ?? workload;

type Pending = { question: string; step: string | null };

/** What one issue's thread is doing. Kept above the dialog, so closing it loses nothing. */
type ThreadState = { draft: string; pending: Pending | null; error: { message: string; question: string } | null };

const IDLE: ThreadState = { draft: "", pending: null, error: null };

/**
 * Ask KubeiQ: a chat on the investigation for follow-up questions, one thread per issue. The
 * questions in flight live here, not in the dialog, so an answer keeps running while it is closed.
 */
export function AskKubeiQ({
  investigationId,
  clusterId,
  diagnoses,
  incidentId,
  onPick,
  open,
  onOpenChange,
}: {
  investigationId: string;
  /** The cluster that was scanned; resource names in answers link to it. */
  clusterId: string;
  diagnoses: Diagnosis[];
  incidentId: string;
  onPick: (incidentId: string) => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const titleId = useId();
  const [threads, setThreads] = useState<Record<string, ThreadState>>({});
  const controllers = useRef(new Map<string, AbortController>());

  useEffect(() => {
    const running = controllers.current;
    return () => running.forEach((controller) => controller.abort());
  }, []);

  const patch = (id: string, change: Partial<ThreadState>) =>
    setThreads((all) => ({ ...all, [id]: { ...(all[id] ?? IDLE), ...change } }));

  const send = async (id: string, text: string) => {
    const question = text.trim();
    if (!question || threads[id]?.pending) return;
    const controller = new AbortController();
    controllers.current.set(id, controller);
    patch(id, { draft: "", error: null, pending: { question, step: null } });
    try {
      const added = await askIncident(
        investigationId,
        id,
        question,
        (step) => {
          if (!controller.signal.aborted) patch(id, { pending: { question, step } });
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      queryClient.setQueryData<ChatThread>(["chat", investigationId, id], (old) => ({
        ai_enabled: true,
        messages: [...(old?.messages ?? []), ...added],
      }));
      patch(id, { pending: null });
    } catch (err) {
      if (controller.signal.aborted) return;
      // Keep the question so it can be sent again.
      patch(id, { pending: null, error: { message: err instanceof Error ? err.message : "Something went wrong", question } });
    }
  };

  /** Stop waiting for an answer; the question goes back into the box. */
  const stop = (id: string) => {
    controllers.current.get(id)?.abort();
    patch(id, { pending: null, draft: threads[id]?.pending?.question ?? "" });
    void queryClient.invalidateQueries({ queryKey: ["chat", investigationId, id] });
  };

  const busy = new Set(Object.keys(threads).filter((id) => threads[id].pending));
  const diagnosis = diagnoses.find((d) => d.incident_id === incidentId);

  return (
    <>
      {open && (
        <Dialog
          labelledBy={titleId}
          onClose={() => onOpenChange(false)}
          placement="right"
          initialFocus="textarea"
          className="flex w-full flex-col bg-bg shadow-overlay sm:mb-6 sm:mr-6 sm:h-[min(600px,calc(100dvh-8rem))] sm:w-[460px] sm:self-end sm:rounded-xl sm:border sm:border-border"
        >
          <header className="flex items-center gap-2 border-b border-border px-4 py-3">
            <SparkleIcon className="text-accent" />
            <h2 id={titleId} className="flex-1 text-sm font-semibold text-fg">
              Ask KubeiQ
            </h2>
            <button
              type="button"
              onClick={() => onOpenChange(false)}
              aria-label="Close"
              className="rounded p-1 text-subtle transition-colors hover:bg-surface hover:text-fg"
            >
              <CloseIcon />
            </button>
          </header>
          <IssuePicker diagnoses={diagnoses} value={incidentId} onChange={onPick} busy={busy} />
          {diagnosis && (
            <Thread
              key={incidentId}
              investigationId={investigationId}
              clusterId={clusterId}
              diagnosis={diagnosis}
              state={threads[incidentId] ?? IDLE}
              onDraft={(draft) => patch(incidentId, { draft })}
              onSend={(text) => void send(incidentId, text)}
              onStop={() => stop(incidentId)}
              onNavigate={() => onOpenChange(false)}
            />
          )}
        </Dialog>
      )}

      {/* Stays mounted under the open dialog, so focus returns to it on close. */}
      <button
        type="button"
        onClick={() => onOpenChange(true)}
        aria-label={busy.size > 0 ? "Ask KubeiQ about these issues (answering)" : "Ask KubeiQ about these issues"}
        title="Ask KubeiQ"
        className="fixed bottom-6 right-6 z-40 flex h-12 w-12 items-center justify-center rounded-full bg-accent text-accent-ink shadow-overlay transition-transform hover:bg-accent-strong active:scale-95"
      >
        <SparkleIcon width={20} height={20} />
        {busy.size > 0 && !open && (
          <span className="absolute right-0 top-0 h-3 w-3 animate-pulse rounded-full border-2 border-bg bg-accent" />
        )}
      </button>
    </>
  );
}

function IssuePicker({
  diagnoses,
  value,
  onChange,
  busy,
}: {
  diagnoses: Diagnosis[];
  value: string;
  onChange: (incidentId: string) => void;
  busy: Set<string>;
}) {
  const [open, setOpen] = useState(false);
  const current = diagnoses.find((d) => d.incident_id === value);
  if (!current) return null;
  return (
    <div className="relative border-b border-border px-4 py-2.5">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-label={`Issue: ${shortName(current.workload)}`}
        className="flex max-w-full items-center gap-2 rounded-md border border-control px-2.5 py-1 text-sm text-fg transition-colors hover:bg-surface"
      >
        <Dot tone={current.severity} />
        <span className="truncate font-medium">{shortName(current.workload)}</span>
        <ChevronDownIcon className="shrink-0 text-subtle" />
      </button>
      {open && (
        <ul className="absolute inset-x-4 top-full z-10 mt-1 max-h-72 overflow-auto rounded-lg border border-border bg-bg p-1 shadow-overlay">
          {diagnoses.map((d) => (
            <li key={d.incident_id}>
              <button
                type="button"
                onClick={() => {
                  onChange(d.incident_id);
                  setOpen(false);
                }}
                className={`flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-sm transition-colors hover:bg-surface ${
                  d.incident_id === value ? "bg-surface-2" : ""
                }`}
              >
                <Dot tone={d.severity} />
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className="font-medium text-fg">{shortName(d.workload)}</span>
                  <span className="truncate text-xs text-subtle">{d.root_cause}</span>
                </span>
                {busy.has(d.incident_id) && <Spinner />}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Thread({
  investigationId,
  clusterId,
  diagnosis,
  state,
  onDraft,
  onSend,
  onStop,
  onNavigate,
}: {
  investigationId: string;
  clusterId: string;
  diagnosis: Diagnosis;
  state: ThreadState;
  onDraft: (draft: string) => void;
  onSend: (text: string) => void;
  onStop: () => void;
  onNavigate: () => void;
}) {
  const incidentId = diagnosis.incident_id;
  const thread = useQuery({
    queryKey: ["chat", investigationId, incidentId],
    queryFn: () => api.chat(investigationId, incidentId),
  });
  const me = useMe();
  const { draft, pending, error } = state;
  const input = useRef<HTMLTextAreaElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const count = thread.data?.messages.length ?? 0;

  useEffect(() => {
    input.current?.focus();
  }, []);

  // Keep the newest message in view.
  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [count, pending, error]);

  // Grow with the text, up to about six lines.
  useEffect(() => {
    const el = input.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 140)}px`;
  }, [draft]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    onSend(draft);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      onSend(draft);
    }
  };

  const messages = thread.data?.messages ?? [];
  const empty = !messages.length && !pending && !error;
  const name = shortName(diagnosis.workload);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto px-4">
        {thread.isPending ? (
          <SkeletonRows rows={4} className="py-5" />
        ) : !thread.data ? (
          <ErrorState title="This conversation did not load" error={thread.error} onRetry={() => thread.refetch()} className="h-full" />
        ) : !thread.data.ai_enabled ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center text-sm">
            <p className="text-muted">Follow-up questions need an AI model</p>
            {me.data?.role === "admin" ? (
              <Link href="/settings#ai" className="font-medium text-accent hover:underline">
                Add a Model
              </Link>
            ) : (
              <span className="text-subtle">Ask an admin to add one</span>
            )}
          </div>
        ) : empty ? (
          <div className="flex h-full flex-col justify-end gap-4 pb-4">
            <div className="flex flex-col gap-1">
              <p className="font-semibold text-fg">Ask about {name}</p>
              <p className="text-sm text-muted">
                Answers start from the diagnosis and check the cluster as it is now
              </p>
            </div>
            <div className="flex flex-col items-start gap-2">
              {SUGGESTIONS.map((suggestion) => (
                <button
                  key={suggestion}
                  type="button"
                  onClick={() => onSend(suggestion)}
                  className="rounded-full border border-border px-3 py-1 text-left text-sm text-muted transition-colors hover:border-control hover:text-fg"
                >
                  {suggestion}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <ol className="flex flex-col">
            {pairs(messages).map(([question, reply]) => (
              <Exchange
                key={question.id}
                question={question.content}
                author={question.author}
                when={<TimeAgo value={question.created_at} />}
              >
                {reply ? (
                  <div className="flex flex-col gap-2">
                    <AnswerText text={reply.content} cluster={clusterId} onNavigate={onNavigate} />
                    <AnsweredBy answer={reply} />
                  </div>
                ) : (
                  <span className="text-muted">No answer was saved for this question</span>
                )}
              </Exchange>
            ))}
            {pending && (
              <Exchange question={pending.question} author={me.data?.username ?? null} when="now">
                <span className="flex items-center gap-2.5 text-sm text-muted" aria-live="polite">
                  <Spinner />
                  {pending.step ?? "Looking into it"}
                </span>
              </Exchange>
            )}
            {error && (
              <Exchange question={error.question} author={me.data?.username ?? null} when="now">
                <div role="alert" className="flex flex-col items-start gap-2">
                  <p className="break-words text-danger">{error.message}</p>
                  <button
                    type="button"
                    onClick={() => onSend(error.question)}
                    className="inline-flex h-8 items-center rounded-md border border-control px-3 text-sm font-medium text-fg transition-colors hover:bg-surface"
                  >
                    Try Again
                  </button>
                </div>
              </Exchange>
            )}
          </ol>
        )}
      </div>

      {thread.data?.ai_enabled && (
        <form onSubmit={submit} className="flex flex-col gap-1.5 border-t border-border p-3">
          <div className="flex items-end gap-2 rounded-lg border border-control bg-bg p-1.5 pl-3 transition-colors focus-within:border-accent">
            <textarea
              ref={input}
              rows={1}
              value={draft}
              maxLength={2000}
              onChange={(e) => onDraft(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder={`Ask about ${name}`}
              aria-label={`Question about ${name}`}
              className="min-h-8 flex-1 resize-none bg-transparent py-1.5 text-sm leading-5 text-fg placeholder:text-subtle"
            />
            {pending ? (
              <button
                type="button"
                onClick={onStop}
                className="inline-flex h-8 shrink-0 items-center rounded-md border border-control bg-bg px-3 text-sm font-medium text-fg transition-colors hover:border-subtle hover:bg-surface active:translate-y-px"
              >
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!draft.trim()}
                className="inline-flex h-8 shrink-0 items-center rounded-md border border-control bg-bg px-3 text-sm font-medium text-fg transition-colors hover:border-subtle hover:bg-surface active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50"
              >
                Ask
              </button>
            )}
          </div>
        </form>
      )}
    </div>
  );
}

function Exchange({
  question,
  author,
  when,
  children,
}: {
  question: string;
  author: string | null;
  when: ReactNode;
  children: ReactNode;
}) {
  return (
    <li className="flex flex-col gap-2.5 border-b border-border py-4 last:border-b-0">
      <div className="flex flex-col gap-0.5">
        <p className="whitespace-pre-wrap break-words text-sm font-semibold text-fg">{question}</p>
        <span className="text-xs text-subtle">
          {author ?? "Someone"} · {when}
        </span>
      </div>
      <div className="text-sm text-fg/90">{children}</div>
    </li>
  );
}

/** Groups the thread into question + answer pairs, oldest first. */
function pairs(messages: ChatMessage[]): [ChatMessage, ChatMessage | undefined][] {
  const result: [ChatMessage, ChatMessage | undefined][] = [];
  for (const message of messages) {
    if (message.role === "user") result.push([message, undefined]);
    else if (result.length && !result[result.length - 1][1]) result[result.length - 1][1] = message;
  }
  return result;
}
