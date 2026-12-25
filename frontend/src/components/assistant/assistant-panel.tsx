"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { Dialog, useConfirm } from "@/components/dialog";
import { AnswerText } from "@/components/doctor/answer-text";
import { CloseIcon, PlusIcon, SparkleIcon } from "@/components/icons";
import { AnsweredBy } from "@/components/shared/answered-by";
import { useScopedClusters } from "@/components/shell/status-bar";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { Spinner, TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import { api, postStream, type AssistantMessage } from "@/lib/api";

export const ASSIST_EVENT = "kubeiq:assist";

/** Open the assistant, optionally with a question to ask right away (Explain buttons use this). */
export function openAssistant(question?: string) {
  window.dispatchEvent(new CustomEvent<{ question?: string }>(ASSIST_EVENT, { detail: { question } }));
}

/** A question being answered. `conversation` is null until its conversation has been created. */
type Flight = { token: number; question: string; step: string | null; conversation: string | null };
type Failure = { message: string; question: string; conversation: string | null };
type View = {
  /** The conversation in view; null is a new one. */
  active: string | null;
  list: boolean;
  flight: Flight | null;
  failure: Failure | null;
};

const BLANK: View = { active: null, list: false, flight: null, failure: null };

/**
 * Everything the assistant remembers between opening and closing its panel: the conversation in
 * view, the draft, and the question being answered. It lives in the top bar button, which is
 * always mounted, so closing the panel loses none of it and an answer keeps arriving.
 */
function useAssistant(cluster: string | null) {
  const queryClient = useQueryClient();
  const [view, setView] = useState<View>(BLANK);
  const [text, setText] = useState("");
  // Answers received here, by conversation, shown until the saved conversation is fetched again.
  const [added, setAdded] = useState<Record<string, AssistantMessage[]>>({});
  const token = useRef(0);
  const abort = useRef<AbortController | null>(null);

  // Conversations belong to a cluster: another cluster in scope starts from a clean view.
  const [owner, setOwner] = useState(cluster);
  if (owner !== cluster) {
    setOwner(cluster);
    setView(BLANK);
    setText("");
  }

  /** Ask in the conversation in view, or in a new one (`fresh`, used by Explain buttons). */
  const ask = async (question: string, fresh = false) => {
    const asked = question.trim();
    if (!asked || !cluster) return;
    if (view.flight && !fresh) return;
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    const mine = ++token.current;
    const current = (v: View) => v.flight?.token === mine;
    let id = fresh ? null : view.active;
    setText("");
    setView({ active: id, list: false, flight: { token: mine, question: asked, step: null, conversation: id }, failure: null });
    try {
      if (!id) {
        const created = (await api.createConversation(cluster)).id;
        id = created;
        setView((v) => (current(v) && v.flight ? { ...v, active: v.active ?? created, flight: { ...v.flight, conversation: created } } : v));
      }
      const conversation = id;
      const stored = await postStream<AssistantMessage[]>(
        `/api/v1/ai/conversations/${conversation}/ask`,
        { message: asked },
        (step) => setView((v) => (current(v) && v.flight ? { ...v, flight: { ...v.flight, step } } : v)),
        controller.signal,
      );
      setAdded((all) => ({ ...all, [conversation]: [...(all[conversation] ?? []), ...stored] }));
      setView((v) => (current(v) ? { ...v, flight: null } : v));
      void queryClient.invalidateQueries({ queryKey: ["conversations", cluster] });
    } catch (error) {
      if (controller.signal.aborted) return;
      const conversation = id;
      const message = error instanceof Error ? error.message : "Something went wrong";
      setView((v) => (current(v) ? { ...v, flight: null, failure: { message, question: asked, conversation } } : v));
      if (conversation) void queryClient.invalidateQueries({ queryKey: ["conversations", cluster] });
    }
  };

  /** Stop waiting for the answer; the question goes back into the box. */
  const stop = () => {
    abort.current?.abort();
    const flight = view.flight;
    if (!flight) return;
    // Only where the question was asked: it does not belong in another conversation's box.
    if (flight.conversation === view.active) setText((draft) => draft || flight.question);
    setView((v) => ({ ...v, flight: null }));
    if (flight.conversation) void queryClient.invalidateQueries({ queryKey: ["conversation", flight.conversation] });
  };

  const show = (id: string | null) => setView((v) => ({ ...v, active: id, list: false, failure: null }));
  const toggleList = () => setView((v) => ({ ...v, list: !v.list }));

  return { cluster, view, text, setText, added, ask, stop, show, toggleList };
}

type Assistant = ReturnType<typeof useAssistant>;

/**
 * The cluster assistant: a panel on the right for the cluster in scope. It answers with the
 * read-only tools it picks (each check shows while it runs), and keeps conversations per user.
 */
export function AssistantPanel() {
  const [open, setOpen] = useState(false);
  const { current } = useScopedClusters();
  const mayAsk = useAccess().somewhere("investigate", current?.id);
  const assistant = useAssistant(current?.id ?? null);
  const titleId = useId();
  const answering = assistant.view.flight !== null;

  const ask = useRef(assistant.ask);
  useEffect(() => {
    ask.current = assistant.ask;
  });
  useEffect(() => {
    const show = (event: Event) => {
      setOpen(true);
      const question = (event as CustomEvent<{ question?: string }>).detail?.question;
      // A question handed over by an Explain button gets its own conversation.
      if (question) void ask.current(question, true);
    };
    window.addEventListener(ASSIST_EVENT, show);
    return () => window.removeEventListener(ASSIST_EVENT, show);
  }, []);

  if (!mayAsk) return null;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-label={answering && !open ? "Assistant (answering)" : "Assistant"}
        aria-expanded={open}
        title="Ask the assistant about this cluster"
        className={`relative flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-sm transition-colors ${
          open ? "bg-frame-hover text-fg" : "text-muted hover:bg-frame-hover hover:text-fg"
        }`}
      >
        <SparkleIcon width={15} height={15} className="text-accent" />
        <span className="hidden md:inline">Assistant</span>
        {answering && !open && <span className="absolute right-0.5 top-0.5 h-2 w-2 animate-pulse rounded-full bg-accent" />}
      </button>
      {open && (
        <Dialog
          labelledBy={titleId}
          onClose={() => setOpen(false)}
          placement="right"
          initialFocus="textarea"
          className="flex w-full flex-col bg-bg shadow-overlay sm:my-2 sm:mr-2 sm:w-[460px] sm:rounded-xl sm:border sm:border-border"
        >
          <Panel titleId={titleId} clusterName={current?.name ?? null} assistant={assistant} onClose={() => setOpen(false)} />
        </Dialog>
      )}
    </>
  );
}

function Panel({
  titleId,
  clusterName,
  assistant,
  onClose,
}: {
  titleId: string;
  clusterName: string | null;
  assistant: Assistant;
  onClose: () => void;
}) {
  const { cluster, view } = assistant;
  const status = useQuery({ queryKey: ["ai-status"], queryFn: api.aiStatus, staleTime: 60_000 });
  const admin = useMe().data?.role === "admin";
  const doctor = useProducts().has("doctor");
  const usable = Boolean(cluster) && status.data?.enabled !== false;

  return (
    <>
      <header className="flex items-center gap-2 border-b border-border px-4 py-3">
        <SparkleIcon className="text-accent" />
        <div className="flex min-w-0 flex-1 flex-col">
          <h2 id={titleId} className="text-sm font-semibold">
            Assistant
          </h2>
          {clusterName && <span className="truncate text-xs text-subtle">{clusterName}</span>}
        </div>
        {usable && (
          <>
            <button type="button" onClick={assistant.toggleList} aria-pressed={view.list} className="rounded-md px-2 py-1 text-sm text-muted hover:bg-surface hover:text-fg">
              {view.list ? "Back" : "History"}
            </button>
            <button
              type="button"
              onClick={() => assistant.show(null)}
              aria-label="New conversation"
              title="New conversation"
              className="rounded-md p-1.5 text-muted hover:bg-surface hover:text-fg"
            >
              <PlusIcon width={15} height={15} />
            </button>
          </>
        )}
        <button type="button" onClick={onClose} aria-label="Close" className="rounded-md p-1.5 text-subtle hover:bg-surface hover:text-fg">
          <CloseIcon />
        </button>
      </header>

      {status.data && !status.data.enabled ? (
        <EmptyState
          className="flex-1"
          title="The Assistant Needs an AI Model"
          text={[!admin && "Ask an admin to add one", doctor && `Known problems still get root causes in Cluster Doctor${admin ? " without one" : ""}`].filter(Boolean).join(". ")}
          action={
            admin && (
              <Link href="/settings#ai" onClick={onClose} className="text-sm font-medium text-accent hover:underline">
                Add a Model
              </Link>
            )
          }
        />
      ) : !cluster ? (
        <EmptyState
          className="flex-1"
          title="No Cluster Connected"
          text={admin ? "The assistant answers about one cluster. Connect one to start" : "Ask an admin to connect a cluster or add you to a project"}
          action={
            admin && (
              <Link href="/settings#clusters" onClick={onClose} className="text-sm font-medium text-accent hover:underline">
                Connect a Cluster
              </Link>
            )
          }
        />
      ) : view.list ? (
        <Conversations cluster={cluster} assistant={assistant} />
      ) : (
        <Thread cluster={cluster} assistant={assistant} onNavigate={onClose} />
      )}
    </>
  );
}

function Conversations({ cluster, assistant }: { cluster: string; assistant: Assistant }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const { view } = assistant;
  const list = useQuery({ queryKey: ["conversations", cluster], queryFn: () => api.conversations(cluster) });
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteConversation(id),
    onSuccess: (_, id) => {
      void queryClient.invalidateQueries({ queryKey: ["conversations", cluster] });
      toast("Conversation deleted");
      if (view.flight?.conversation === id) assistant.stop();
      if (id === view.active) assistant.show(null);
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "The conversation was not deleted"),
  });

  const ask = async (id: string, title: string) => {
    const sure = await confirm({
      title: `Delete "${title}"?`,
      text: "The conversation and its answers are removed for good",
      action: "Delete",
    });
    if (sure) remove.mutate(id);
  };

  if (list.isPending) return <SkeletonRows rows={5} className="p-5" />;
  if (!list.data) return <ErrorState className="flex-1" title="Conversations did not load" error={list.error} onRetry={() => list.refetch()} />;
  if (list.data.length === 0) {
    return (
      <EmptyState
        className="flex-1"
        title="No Conversations Yet"
        text="Questions you ask about this cluster are kept here"
        action={
          <button type="button" onClick={() => assistant.show(null)} className="text-sm font-medium text-accent hover:underline">
            Ask a Question
          </button>
        }
      />
    );
  }
  return (
    <ul className="flex min-h-0 flex-1 flex-col overflow-y-auto p-2">
      {list.data.map((c) => (
        <ConversationRow
          key={c.id}
          id={c.id}
          title={c.title}
          updatedAt={c.updated_at}
          active={c.id === view.active}
          answering={view.flight?.conversation === c.id}
          onOpen={() => assistant.show(c.id)}
          onDelete={() => void ask(c.id, c.title)}
        />
      ))}
    </ul>
  );
}

function ConversationRow({
  id,
  title,
  updatedAt,
  active,
  answering,
  onOpen,
  onDelete,
}: {
  id: string;
  title: string;
  updatedAt: string;
  active: boolean;
  answering: boolean;
  onOpen: () => void;
  onDelete: () => void;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(title);
  const rename = useMutation({
    mutationFn: (name: string) => api.renameConversation(id, name),
    onSuccess: () => {
      setEditing(false);
      toast("Conversation renamed");
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "The name was not saved"),
  });
  const save = () => {
    const name = value.trim();
    if (rename.isPending) return;
    if (!name || name === title) return setEditing(false);
    rename.mutate(name);
  };
  // Always visible: a hover-only action cannot be reached by touch or keyboard.
  const action = "rounded px-1.5 py-1 text-xs text-subtle transition-colors";
  return (
    <li className={`flex items-center gap-1 rounded-lg px-3 py-1.5 text-sm ${active ? "bg-surface-2" : "hover:bg-surface"}`}>
      {editing ? (
        <input
          autoFocus
          value={value}
          maxLength={120}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") save();
            if (e.key === "Escape") {
              // Leave the name as it was; the panel stays open.
              e.stopPropagation();
              setEditing(false);
            }
          }}
          onBlur={save}
          aria-label="Conversation name"
          className="h-7 min-w-0 flex-1 rounded-md border border-control bg-bg px-2 focus:border-accent"
        />
      ) : (
        <button type="button" onClick={onOpen} aria-current={active ? "true" : undefined} className="flex min-w-0 flex-1 flex-col py-0.5 text-left">
          <span className="flex min-w-0 items-center gap-2">
            <span className="truncate">{title}</span>
            {answering && <Spinner />}
          </span>
          <TimeAgo value={updatedAt} className="text-xs text-subtle" />
        </button>
      )}
      {!editing && (
        <>
          <button
            type="button"
            onClick={() => {
              setValue(title);
              setEditing(true);
            }}
            aria-label={`Rename ${title}`}
            className={`${action} hover:bg-surface-2 hover:text-fg`}
          >
            Rename
          </button>
          <button type="button" onClick={onDelete} aria-label={`Delete ${title}`} className={`${action} hover:bg-danger-soft hover:text-danger`}>
            Delete
          </button>
        </>
      )}
    </li>
  );
}

function Thread({ cluster, assistant, onNavigate }: { cluster: string; assistant: Assistant; onNavigate: () => void }) {
  const { view, text, setText, ask, stop } = assistant;
  const conversationId = view.active;
  const thread = useQuery({
    queryKey: ["conversation", conversationId],
    queryFn: () => api.conversation(conversationId!),
    enabled: Boolean(conversationId),
  });
  const suggestions = useQuery({
    queryKey: ["assistant-suggestions", cluster],
    queryFn: () => api.suggestions(cluster),
    enabled: !conversationId,
    staleTime: 60_000,
  });
  const bottom = useRef<HTMLDivElement>(null);
  const saved = thread.data?.messages ?? [];
  const extra = conversationId ? (assistant.added[conversationId] ?? []) : [];
  const shown = [...saved, ...extra.filter((m) => !saved.some((s) => s.id === m.id))];
  const flight = view.flight && view.flight.conversation === conversationId ? view.flight : null;
  const failure = view.failure && view.failure.conversation === conversationId ? view.failure : null;
  const elsewhere = view.flight !== null && !flight;
  // A conversation that was just created is still empty on the server: nothing to wait for.
  const loading = Boolean(conversationId) && thread.isPending && shown.length === 0 && !flight;
  const step = flight?.step ?? null;

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [shown.length, step, flight, failure]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void ask(text);
  };

  return (
    <>
      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-4 py-4">
        {loading ? (
          <SkeletonRows rows={5} />
        ) : thread.error && shown.length === 0 && !flight ? (
          <ErrorState className="flex-1" title="This conversation did not load" error={thread.error} onRetry={() => thread.refetch()} />
        ) : (
          shown.length === 0 &&
          !flight &&
          !failure && (
            <div className="flex flex-col gap-3">
              <p className="text-sm text-muted">Ask about this cluster. The assistant looks at it live, read-only</p>
              {suggestions.isPending && suggestions.fetchStatus !== "idle" ? (
                <SkeletonRows rows={3} />
              ) : (
                <div className="flex flex-col gap-1.5">
                  {(suggestions.data ?? []).map((s) => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => void ask(s)}
                      className="rounded-lg border border-border px-3 py-2 text-left text-sm text-fg transition-colors hover:border-subtle hover:bg-surface"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )
        )}
        {shown.map((m) =>
          m.role === "user" ? (
            <p key={m.id} className="self-end whitespace-pre-wrap break-words rounded-lg bg-surface-2 px-3 py-2 text-sm">
              {m.content}
            </p>
          ) : (
            <div key={m.id} className="flex flex-col gap-2 text-sm">
              {m.steps.length > 0 && <p className="text-xs text-subtle">Looked at: {m.steps.join(" · ")}</p>}
              <AnswerText text={m.content} cluster={cluster} onNavigate={onNavigate} />
              <AnsweredBy answer={m} />
            </div>
          ),
        )}
        {flight && (
          <>
            <p className="self-end whitespace-pre-wrap break-words rounded-lg bg-surface-2 px-3 py-2 text-sm">{flight.question}</p>
            <p className="flex items-center gap-2 text-sm text-muted" aria-live="polite">
              <Spinner />
              {step ?? "Thinking"}
            </p>
          </>
        )}
        {failure && (
          <>
            <p className="self-end whitespace-pre-wrap break-words rounded-lg bg-surface-2 px-3 py-2 text-sm">{failure.question}</p>
            <div role="alert" className="flex flex-col items-start gap-2 text-sm">
              <p className="break-words text-danger">{failure.message}</p>
              <button
                type="button"
                onClick={() => void ask(failure.question)}
                className="inline-flex h-8 items-center rounded-md border border-control px-3 font-medium text-fg transition-colors hover:bg-surface"
              >
                Try Again
              </button>
            </div>
          </>
        )}
        <div ref={bottom} />
      </div>
      {elsewhere && (
        <p className="flex items-center gap-2 border-t border-border px-4 py-2 text-sm text-muted">
          <Spinner />
          <span className="flex-1">Still answering in another conversation</span>
          <button type="button" onClick={stop} className="font-medium text-fg hover:underline">
            Stop
          </button>
        </p>
      )}
      <form onSubmit={submit} className="flex items-end gap-2 border-t border-border p-3">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void ask(text);
            }
          }}
          rows={2}
          maxLength={2000}
          placeholder="Why is checkout slow? Which pods restarted today?"
          aria-label="Question"
          className="min-h-11 flex-1 resize-none rounded-lg border border-control bg-bg px-3 py-2 text-sm focus:border-accent"
        />
        {flight ? (
          <button type="button" onClick={stop} className="h-11 rounded-lg border border-control bg-bg px-4 text-sm font-semibold text-fg transition-colors hover:bg-surface">
            Stop
          </button>
        ) : (
          <button
            type="submit"
            disabled={!text.trim() || view.flight !== null}
            className="h-11 rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink transition-colors hover:bg-accent-strong disabled:opacity-50"
          >
            Ask
          </button>
        )}
      </form>
    </>
  );
}
