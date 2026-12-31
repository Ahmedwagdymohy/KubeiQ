"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Modal, useConfirm } from "@/components/dialog";
import { DownloadIcon } from "@/components/icons";
import { Choice, dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Switch, textAction } from "@/components/settings/fields";
import { PlanNote } from "@/components/settings/plan-usage";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { activityExportUrl, api, type ActivityFilters, type ActivitySettings, type ActivityStreamInput, type StreamState } from "@/lib/api";

const KEY = ["activity", "settings"];

/** Null until the plan is known. Without a license there is nothing to ask the server for. */
function useFeatures() {
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  return plan.data ? { has: (name: string) => plan.data.features.includes(name), license: plan.data.license } : null;
}

// Export

/** Midnight at the start of a day the user picked, on their own clock. */
const startOf = (day: string, plus = 0) => {
  const [year, month, date] = day.split("-").map(Number);
  return new Date(year, month - 1, date + plus).toISOString();
};

/** The Export button beside Refresh; nothing without the feature. */
export function ActivityExport({ filters }: { filters: ActivityFilters }) {
  const features = useFeatures();
  const [open, setOpen] = useState(false);
  if (!features?.has("audit-export")) return null;
  return (
    <>
      <button type="button" className={`${secondaryButton} h-8 px-3`} onClick={() => setOpen(true)}>
        <DownloadIcon width={14} height={14} />
        Export
      </button>
      {open && <ExportDialog filters={filters} onClose={() => setOpen(false)} />}
    </>
  );
}

function ExportDialog({ filters, onClose }: { filters: ActivityFilters; onClose: () => void }) {
  const [format, setFormat] = useState<"csv" | "jsonl" | "otlp">("csv");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const backwards = Boolean(from && to && from > to);
  const url = activityExportUrl(format, { since: from ? startOf(from) : undefined, until: to ? startOf(to, 1) : undefined }, filters);
  const filtered = Object.values(filters).some(Boolean);
  return (
    <Modal title="Export Activity" onClose={onClose}>
      <div className="flex flex-col gap-5 p-5">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="From">
            <input type="date" className={input} value={from} onChange={(e) => setFrom(e.target.value)} />
          </Field>
          <Field label="To">
            <input type="date" className={input} value={to} onChange={(e) => setTo(e.target.value)} />
          </Field>
        </div>
        <div role="radiogroup" aria-label="Format" className="flex flex-wrap gap-2">
          <Choice selected={format === "csv"} onSelect={() => setFormat("csv")}>
            CSV
          </Choice>
          <Choice selected={format === "jsonl"} onSelect={() => setFormat("jsonl")}>
            JSON Lines
          </Choice>
          <Choice selected={format === "otlp"} onSelect={() => setFormat("otlp")}>
            OpenTelemetry logs
          </Choice>
        </div>
        <p className="text-sm text-muted">
          {from || to ? "Both days are included. " : "Leave the dates empty for everything. "}
          {filtered ? "Only events that match the filters on the page are exported. " : ""}
          The export is recorded in Activity
        </p>
        {backwards && (
          <p role="alert" className="text-sm text-danger">
            The last day is before the first
          </p>
        )}
        <div className="flex flex-wrap items-center gap-4">
          {backwards ? (
            <button type="button" className={primaryButton} disabled>
              Download
            </button>
          ) : (
            <a href={url} download className={primaryButton} onClick={onClose}>
              Download
            </a>
          )}
          <button type="button" className={textAction} onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </Modal>
  );
}

// Retention and the stream

/** Under the log: how long it is kept and where it is sent. One quiet line without the features. */
export function ActivityRecords() {
  const features = useFeatures();
  const settings = useQuery({ queryKey: KEY, queryFn: api.activitySettings, enabled: Boolean(features?.license), refetchInterval: 10_000 });
  if (!features) return null;
  const data = settings.data;
  const retention = features.has("audit-retention") || Boolean(data?.retention.days);
  const stream = features.has("audit-stream") || Boolean(data?.stream.host || data?.stream.log.on);
  if (!retention && !stream) {
    if (features.has("audit-export")) return null;
    return (
      <PlanNote flag="audit-export" className="text-[13px] text-subtle">
        Activity is kept until you clear it. Export, retention and a live stream are
      </PlanNote>
    );
  }
  return (
    <div className="flex flex-col gap-6 border-t border-border pt-5">
      <QueryState query={settings} rows={3} title="The activity settings did not load" />
      {data && retention && <Retention settings={data} />}
      {data && stream && <Stream settings={data} />}
    </div>
  );
}

function useSaved() {
  const queryClient = useQueryClient();
  return (next: ActivitySettings) => {
    queryClient.setQueryData(KEY, next);
    void queryClient.invalidateQueries({ queryKey: ["audit"] });
  };
}

const PERIODS: [number, string][] = [
  [0, "For ever"],
  [30, "30 days"],
  [90, "90 days"],
  [180, "6 months"],
  [365, "1 year"],
  [730, "2 years"],
  [2555, "7 years"],
];

function Retention({ settings }: { settings: ActivitySettings }) {
  const { licensed, days } = settings.retention;
  const saved = useSaved();
  const toast = useToast();
  const confirm = useConfirm();
  const save = useMutation({
    mutationFn: (value: number) => api.saveActivityRetention(value || null),
    onSuccess: (next) => {
      saved(next);
      toast("Saved");
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const value = days ?? 0;
  const labelOf = (d: number) => PERIODS.find(([p]) => p === d)?.[1] ?? `${d} days`;
  const change = async (next: number) => {
    const shorter = next !== 0 && (value === 0 || next < value);
    if (
      shorter &&
      !(await confirm({
        title: `Keep only ${labelOf(next)}?`,
        text: "Older events are deleted now, and every day from then on. This cannot be undone",
        action: "Delete Older",
        danger: true,
      }))
    )
      return;
    save.mutate(next);
  };
  if (!licensed)
    return <Paused title="Keep for">{labelOf(value)}, paused: the license does not include it, so nothing is deleted</Paused>;
  return (
    <Field label="Keep for" hint="The last sign-in of each user always stays">
      <select className={`${input} sm:max-w-48`} value={value} disabled={save.isPending} onChange={(e) => void change(Number(e.target.value))}>
        {PERIODS.map(([d, label]) => (
          <option key={d} value={d}>
            {label}
          </option>
        ))}
        {!PERIODS.some(([d]) => d === value) && <option value={value}>{value} days</option>}
      </select>
    </Field>
  );
}

function Paused({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1 text-sm">
      <span className="font-medium">{title}</span>
      <span className="text-muted">{children}</span>
    </div>
  );
}

const count = (n: number) => `${n.toLocaleString("en-GB")} ${n === 1 ? "event" : "events"}`;

function Delivery({ at }: { at: StreamState }) {
  if (at.state === "off") return <span className="text-warning">Off: nothing is sent. Turning it on continues where it stopped</span>;
  if (at.state === "paused") return <span className="text-warning">Paused: the license does not include it. {at.behind > 0 && `${count(at.behind)} waiting`}</span>;
  return (
    <>
      {at.state === "failing" && (
        <span className="break-words text-danger">
          {at.error}. Failing since <TimeAgo value={at.failing_since} />, trying again
        </span>
      )}
      <span className="text-muted">
        {at.last_delivered ? (
          <>
            Last delivered <TimeAgo value={at.last_delivered} />
          </>
        ) : (
          "Nothing delivered yet"
        )}
        {at.behind > 0 ? (
          <>
            {" · "}
            {count(at.behind)} waiting, the oldest from <TimeAgo value={at.behind_since} />
          </>
        ) : (
          at.last_delivered && " · Up to date"
        )}
      </span>
    </>
  );
}

function Stream({ settings }: { settings: ActivitySettings }) {
  const { stream } = settings;
  const [editing, setEditing] = useState(false);
  const saved = useSaved();
  const toast = useToast();
  const confirm = useConfirm();
  const failed = (e: unknown) => toast.error((e as Error).message);
  const save = useMutation({
    mutationFn: (change: Partial<ActivityStreamInput>) => api.saveActivityStream({ webhook: stream.webhook.on, log: stream.log.on, ...change }),
    onSuccess: (next) => {
      saved(next);
      toast("Saved");
    },
    onError: failed,
  });
  const remove = useMutation({
    mutationFn: api.removeActivityReceiver,
    onSuccess: (next) => {
      saved(next);
      setEditing(false);
      toast("Receiver removed");
    },
    onError: failed,
  });
  const test = useMutation({
    mutationFn: api.testActivityStream,
    onSuccess: (result) => (result.ok ? toast("Test event delivered") : toast.error(result.error ?? "The test event did not arrive")),
    onError: failed,
  });
  const askRemove = async () => {
    if (
      await confirm({
        title: `Remove ${stream.host}?`,
        text: "The address and the signing secret are deleted, and events that wait are not sent. The activity log here stays",
        action: "Remove",
        danger: true,
      })
    )
      remove.mutate();
  };
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <h2 className="text-sm font-medium">Live Stream</h2>
          <p className="text-[13px] text-subtle">Every new event goes to your own collector within seconds, signed, and again until it arrives</p>
        </div>
        {!stream.host && !editing && stream.licensed && (
          <button type="button" className={secondaryButton} onClick={() => setEditing(true)}>
            Add Receiver
          </button>
        )}
      </div>
      {stream.host && !editing && (
        <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-bg px-4 py-3">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
            <span className="min-w-0 break-all font-medium">{stream.host}</span>
            <span className="ml-auto flex flex-wrap items-center gap-3">
              {stream.licensed && (
                <>
                  <button type="button" className={textAction} disabled={test.isPending} onClick={() => test.mutate()}>
                    {test.isPending ? "Sending" : "Send Test"}
                  </button>
                  <button type="button" className={textAction} disabled={save.isPending} onClick={() => save.mutate({ webhook: !stream.webhook.on })}>
                    {stream.webhook.on ? "Turn Off" : "Turn On"}
                  </button>
                  <button type="button" className={textAction} onClick={() => setEditing(true)}>
                    Edit
                  </button>
                </>
              )}
              <button type="button" className={dangerAction} disabled={remove.isPending} onClick={() => void askRemove()}>
                Remove
              </button>
            </span>
          </div>
          <div className="flex flex-col gap-0.5 text-xs">
            <Delivery at={stream.webhook} />
          </div>
        </div>
      )}
      {editing && (
        <ReceiverForm
          stream={stream}
          onDone={(next) => {
            if (next) {
              saved(next);
              toast("Receiver saved");
            }
            setEditing(false);
          }}
        />
      )}
      {stream.licensed && (
        <Switch
          checked={stream.format === "otlp"}
          onChange={(otlp) => save.mutate({ format: otlp ? "otlp" : "kubeiq" })}
          label="Send events as OpenTelemetry logs (OTLP JSON), for a collector"
        />
      )}
      {stream.licensed ? (
        <Switch checked={stream.log.on} onChange={(log) => save.mutate({ log })} label="Also write each event to KubeiQ's own log, as a line of JSON" />
      ) : (
        stream.log.on && <p className="text-sm text-muted">Writing events to KubeiQ&apos;s own log is paused: the license does not include it</p>
      )}
      {stream.log.state === "failing" && <p className="text-xs text-danger">KubeiQ&apos;s log: {stream.log.error}</p>}
    </div>
  );
}

function ReceiverForm({ stream, onDone }: { stream: ActivitySettings["stream"]; onDone: (next?: ActivitySettings) => void }) {
  const [url, setUrl] = useState("");
  const [secret, setSecret] = useState("");
  const save = useMutation({
    mutationFn: () => api.saveActivityStream({ webhook: true, log: stream.log.on, url: url.trim() || undefined, secret: secret || undefined }),
    onSuccess: (next) => onDone(next),
  });
  const ready = (url.trim() || stream.host) && (secret ? secret.length >= 16 : stream.secret_set);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-4 rounded-lg border border-border bg-bg p-4">
      <Field label="Address" hint={stream.host ? "Configured. Type a new address to replace it" : "Each event is one HTTPS POST with a JSON body"}>
        <input
          className={`${input} font-mono text-[13px]`}
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder={stream.host ?? "https://collector.example.com/kubeiq"}
          autoComplete="off"
          spellCheck={false}
        />
      </Field>
      <Field
        label="Signing secret"
        hint={
          stream.secret_set
            ? "Configured. Type a new secret to replace it"
            : "At least 16 characters. Requests carry X-KubeiQ-Signature: sha256=<HMAC of the body>"
        }
      >
        <input
          type="password"
          className={`${input} font-mono text-[13px]`}
          value={secret}
          onChange={(e) => setSecret(e.target.value)}
          placeholder={stream.secret_set ? "Configured" : ""}
          autoComplete="new-password"
        />
      </Field>
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {(save.error as Error).message}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-4">
        <button type="submit" className={primaryButton} disabled={!ready || save.isPending}>
          {save.isPending ? "Saving" : stream.host ? "Save" : "Add Receiver"}
        </button>
        <button type="button" className={textAction} onClick={() => onDone()}>
          Cancel
        </button>
      </div>
    </form>
  );
}
