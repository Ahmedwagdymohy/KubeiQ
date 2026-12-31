"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";

import { INPUT, money, OUTLINED, PRIMARY } from "@/components/cost/shared";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { useAccess } from "@/hooks/use-access";
import { useMe } from "@/hooks/use-me";
import { api, type SleepHours, type SleepSchedule } from "@/lib/api";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const SYSTEM = /^(kube-.*|.*-system|default)$/;
const HOLD: [number, string][] = [
  [2, "2 hours"],
  [4, "4 hours"],
  [8, "8 hours"],
  [24, "A day"],
];

function when(value: string): string {
  return new Date(value).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" });
}

function days(list: number[]): string {
  const run = list.length > 2 && list.every((d, i) => i === 0 || d === list[i - 1] + 1);
  return run ? `${DAYS[list[0]]} to ${DAYS[list[list.length - 1]]}` : list.map((d) => DAYS[d]).join(", ");
}

/** The hours a namespace is awake. Used to add a schedule and to change one. */
function Hours({ value, onChange }: { value: SleepHours; onChange: (next: SleepHours) => void }) {
  const toggle = (day: number) => onChange({ ...value, days: value.days.includes(day) ? value.days.filter((d) => d !== day) : [...value.days, day].sort() });
  return (
    <div className="flex flex-wrap items-end gap-x-6 gap-y-4">
      <fieldset className="flex flex-col gap-1.5 text-sm">
        <legend className="mb-1.5 font-medium">Awake on</legend>
        <div className="flex gap-1">
          {DAYS.map((day, i) => (
            <button
              key={day}
              type="button"
              aria-pressed={value.days.includes(i)}
              onClick={() => toggle(i)}
              className={`h-9 w-11 rounded-lg border text-sm font-medium transition-colors ${
                value.days.includes(i) ? "border-accent bg-accent/10 text-fg" : "border-control text-muted hover:text-fg"
              }`}
            >
              {day}
            </button>
          ))}
        </div>
      </fieldset>
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="font-medium">From</span>
        <input type="time" required value={value.wake_at} onChange={(e) => onChange({ ...value, wake_at: e.target.value })} className={`${INPUT} tabular-nums`} />
      </label>
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="font-medium">To</span>
        <input type="time" required value={value.sleep_at} onChange={(e) => onChange({ ...value, sleep_at: e.target.value })} className={`${INPUT} tabular-nums`} />
      </label>
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="font-medium">Time zone</span>
        <input value={value.timezone} maxLength={64} spellCheck={false} onChange={(e) => onChange({ ...value, timezone: e.target.value.trim() })} className={`${INPUT} w-48`} />
      </label>
    </div>
  );
}

const valid = (h: SleepHours) => h.days.length > 0 && /^\d\d:\d\d$/.test(h.wake_at) && /^\d\d:\d\d$/.test(h.sleep_at) && h.wake_at !== h.sleep_at && h.timezone.length > 0;

function Add({ cluster, taken, onDone }: { cluster: string; taken: string[]; onDone: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const access = useAccess();
  const namespaces = useQuery({ queryKey: ["namespaces", cluster], queryFn: () => api.namespaces(cluster), staleTime: 60_000 });
  const free = (namespaces.data ?? []).filter((n) => !SYSTEM.test(n) && !taken.includes(n) && access.can("scale", cluster, n));
  const [namespace, setNamespace] = useState("");
  const [hours, setHours] = useState<SleepHours>(() => ({
    days: [0, 1, 2, 3, 4],
    wake_at: "08:00",
    sleep_at: "19:00",
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    enabled: true,
  }));
  const add = useMutation({
    mutationFn: () => api.addCostSleep({ ...hours, cluster_id: cluster, namespace }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["cost-sleep", cluster] });
      toast("Schedule set. KubeiQ follows it from the next minute");
      onDone();
    },
  });
  const ready = namespace !== "" && valid(hours);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready) add.mutate();
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-4 rounded-lg border border-border p-4">
      <label className="flex max-w-xs flex-col gap-1.5 text-sm">
        <span className="font-medium">Namespace</span>
        <select autoFocus value={namespace} onChange={(e) => setNamespace(e.target.value)} className={INPUT}>
          <option value="">Choose a namespace</option>
          {free.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>
      <Hours value={hours} onChange={setHours} />
      <p className="max-w-2xl text-sm text-muted">
        Outside these hours KubeiQ scales every Deployment and StatefulSet in the namespace to zero, and gives each its replicas back when the hours begin. CronJobs, DaemonSets and anything Argo
        CD or Flux manages keep running.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" disabled={!ready || add.isPending} className={PRIMARY}>
          Set Schedule
        </button>
        <button type="button" onClick={onDone} className={OUTLINED}>
          Cancel
        </button>
        <span className="text-xs text-subtle">Recorded in the activity log</span>
        {add.error && <span className="text-sm text-danger">{add.error.message}</span>}
      </div>
    </form>
  );
}

function Row({ s, cluster }: { s: SleepSchedule; cluster: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const may = useAccess().can("scale", cluster, s.namespace);
  const [editing, setEditing] = useState<SleepHours | null>(null);
  const [hold, setHold] = useState(2);
  const done = (text: string) => () => {
    void queryClient.invalidateQueries({ queryKey: ["cost-sleep", cluster] });
    void queryClient.invalidateQueries({ queryKey: ["cost-report"] });
    toast(text);
    setEditing(null);
  };
  const body = (h: SleepHours) => ({ ...h, cluster_id: cluster, namespace: s.namespace });
  const save = useMutation({ mutationFn: (h: SleepHours) => api.saveCostSleep(s.id, body(h)), onSuccess: done("Schedule saved") });
  const wake = useMutation({ mutationFn: () => api.wakeCostSleep(s.id, hold), onSuccess: done(`${s.namespace} is waking`) });
  const remove = useMutation({ mutationFn: () => api.removeCostSleep(s.id), onSuccess: done("Schedule removed") });
  const busy = save.isPending || wake.isPending || remove.isPending;
  const error = save.error ?? wake.error ?? remove.error;
  const asleep = s.state === "asleep";
  const current: SleepHours = { days: s.days, wake_at: s.wake_at, sleep_at: s.sleep_at, timezone: s.timezone, enabled: s.enabled };

  let next = "";
  if (!s.enabled) next = "The schedule is off";
  else if (s.awake_until) next = `Kept awake until ${when(s.awake_until)}`;
  else if (s.next_change) next = `${asleep ? "Wakes" : "Sleeps"} ${when(s.next_change)}`;

  return (
    <li className="flex flex-col gap-4 rounded-lg border border-border p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-0.5">
          <span className="font-mono text-sm font-semibold">{s.namespace}</span>
          <span className="text-sm text-muted">
            Awake {days(s.days)}, {s.wake_at} to {s.sleep_at} ({s.timezone})
          </span>
        </div>
        <div className="flex flex-col items-end gap-0.5 text-sm">
          <span className={`font-medium ${asleep ? "text-fg" : "text-healthy"}`}>{asleep ? `Asleep, ${s.held.length} ${s.held.length === 1 ? "workload" : "workloads"} at zero` : "Awake"}</span>
          <span className="text-subtle">{next}</span>
        </div>
      </div>

      {s.paused && <p className="rounded-lg bg-warning-soft px-3 py-2 text-sm">{s.paused}.</p>}

      <p className="text-sm text-muted">
        Asleep {Math.round(s.asleep_share * 100)}% of the week, which frees about <span className="font-medium text-fg">{money(s.monthly, s.currency)}</span> a month. Freed so far: about{" "}
        {money(s.saved, s.currency)}.
      </p>

      {asleep && s.held.length > 0 && (
        <p className="text-sm text-muted">
          At zero now:{" "}
          {s.held.map((h, i) => (
            <span key={`${h.kind}/${h.name}`}>
              {i > 0 && ", "}
              <span className="font-mono text-[13px] text-fg">{h.name}</span> ({h.replicas})
            </span>
          ))}
        </p>
      )}
      {s.skipped.length > 0 && (
        <ul className="flex flex-col gap-1 text-sm text-muted">
          {s.skipped.map((k) => (
            <li key={`${k.kind}/${k.name}`}>
              <span className="font-mono text-[13px] text-fg">{k.name}</span> kept running: {k.reason}
            </li>
          ))}
        </ul>
      )}

      {editing && (
        <form
          className="flex flex-col gap-4 border-t border-border pt-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid(editing)) save.mutate(editing);
          }}
        >
          <Hours value={editing} onChange={setEditing} />
          <div className="flex gap-3">
            <button type="submit" disabled={!valid(editing) || busy} className={OUTLINED}>
              Save Hours
            </button>
            <button type="button" onClick={() => setEditing(null)} className="text-sm font-medium text-muted hover:text-fg">
              Cancel
            </button>
          </div>
        </form>
      )}

      {may && !editing && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-border pt-3 text-sm">
          {asleep && (
            <span className="flex items-center gap-2">
              <button type="button" disabled={busy} onClick={() => wake.mutate()} className={OUTLINED}>
                Wake Now
              </button>
              <span className="text-muted">for</span>
              <select value={hold} onChange={(e) => setHold(Number(e.target.value))} aria-label="Keep awake for" className={INPUT}>
                {HOLD.map(([hours, label]) => (
                  <option key={hours} value={hours}>
                    {label}
                  </option>
                ))}
              </select>
            </span>
          )}
          <button type="button" disabled={busy} onClick={() => setEditing(current)} className="font-medium text-accent hover:underline">
            Change Hours
          </button>
          <button type="button" disabled={busy} onClick={() => save.mutate({ ...current, enabled: !s.enabled })} className="font-medium text-accent hover:underline">
            {s.enabled ? "Turn Off" : "Turn On"}
          </button>
          <button type="button" disabled={busy} onClick={() => remove.mutate()} className="font-medium text-muted hover:text-danger">
            Remove
          </button>
          <span className="ml-auto text-xs text-subtle">Set by {s.username}</span>
        </div>
      )}
      {error && (
        <p role="alert" className="break-words text-sm text-danger">
          {error.message}
        </p>
      )}
    </li>
  );
}

/**
 * Sleep schedules (ADR 0065): namespaces that are not production scale to zero outside their
 * hours. Each schedule is a cluster change a person set; KubeiQ follows it and records every step.
 */
export function SleepView({ cluster }: { cluster: string }) {
  const admin = useMe().data?.role === "admin";
  const maySomewhere = useAccess().somewhere("scale", cluster);
  const [adding, setAdding] = useState(false);
  const sleep = useQuery({ queryKey: ["cost-sleep", cluster], queryFn: () => api.costSleep(cluster), staleTime: 15_000, refetchInterval: 60_000 });
  if (sleep.isPending) return <SkeletonRows rows={6} />;
  if (sleep.isError) return <ErrorState title="Sleep schedules did not load" error={sleep.error} onRetry={() => sleep.refetch()} />;
  const { schedules, production, changes } = sleep.data;
  const canAdd = changes && !production && maySomewhere;
  const addButton = (
    <button type="button" onClick={() => setAdding(true)} className={PRIMARY}>
      Add Schedule
    </button>
  );

  let blocked: ReactNode = null;
  if (production) blocked = "This cluster is labelled production. Sleep schedules are for clusters that are not.";
  else if (!changes)
    blocked = admin ? (
      <>
        Sleep schedules change the cluster, and cluster changes are turned off.{" "}
        <Link href="/settings#changes" className="font-medium text-accent hover:underline">
          Turn them on in Settings
        </Link>
      </>
    ) : (
      "Sleep schedules change the cluster, and cluster changes are turned off. An admin can turn them on in Settings."
    );
  else if (!maySomewhere) blocked = "Your role cannot scale workloads in this cluster, so you cannot set schedules here.";

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted">
          Development and staging namespaces rarely need to run at night or at the weekend. Give one its working hours and KubeiQ scales it to zero outside them, then brings it back.
        </p>
        {canAdd && !adding && schedules.length > 0 && addButton}
      </div>
      {blocked && <p className="max-w-2xl rounded-lg bg-surface-2 px-3 py-2 text-sm">{blocked}</p>}
      {adding && <Add cluster={cluster} taken={schedules.map((s) => s.namespace)} onDone={() => setAdding(false)} />}
      {schedules.length === 0 && !adding ? (
        <EmptyState
          title="No sleep schedules yet"
          text="A namespace that is awake on weekdays from 08:00 to 19:00 sleeps two thirds of the week."
          action={canAdd ? addButton : undefined}
        />
      ) : (
        <ul className="grid gap-4 xl:grid-cols-2">
          {schedules.map((s) => (
            <Row key={s.id} s={s} cluster={cluster} />
          ))}
        </ul>
      )}
      {schedules.length > 0 && (
        <p className="max-w-3xl text-sm text-subtle">
          Estimates. A sleeping namespace frees room on the nodes; the bill falls when the cluster autoscaler removes the nodes that emptied.
        </p>
      )}
    </div>
  );
}
