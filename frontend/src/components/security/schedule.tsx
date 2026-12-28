"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Modal } from "@/components/dialog";
import { Choice, Field, input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type ScanPlan, type SecurityStatus } from "@/lib/api";
import { exactTime } from "@/lib/time";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const MODES: [ScanPlan["mode"], string][] = [
  ["off", "Off"],
  ["daily", "Daily"],
  ["weekly", "Weekly"],
  ["hours", "Every few hours"],
];
const hourText = (hour: number) => `${String(hour).padStart(2, "0")}:00`;

function said(plan: ScanPlan): string {
  if (plan.mode === "hours") return plan.every === 1 ? "every hour" : `every ${plan.every} hours`;
  const at = `at ${hourText(plan.hour)} (${plan.timezone})`;
  return plan.mode === "daily" ? `daily ${at}` : `every ${DAYS[plan.weekday]} ${at}`;
}

/** When this cluster is scanned by itself, how the last of those scans went, and when the next is. */
export function ScheduleLine({ cluster, name, status }: { cluster: string; name: string; status: SecurityStatus }) {
  const [editing, setEditing] = useState(false);
  const me = useMe();
  const admin = me.data?.role === "admin";
  const { schedule: plan, last_scheduled: last } = status;
  const on = plan.mode !== "off";
  return (
    <div className="flex flex-col gap-1 text-sm">
      <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-muted">
        {on ? (
          <>
            <span>Scans {said(plan)}</span>
            {plan.next_run_at && (
              <span>
                Next <time dateTime={plan.next_run_at}>{exactTime(plan.next_run_at)}</time>
              </span>
            )}
          </>
        ) : (
          <span>No scheduled scans</span>
        )}
        {last && (
          <span>
            Last scheduled scan <TimeAgo value={last.started_at} />
            {last.status === "failed" ? <span className="text-danger"> failed: {last.error}</span> : last.status === "running" ? " is running" : " finished"}
          </span>
        )}
        {admin && (
          <button type="button" onClick={() => setEditing(true)} className="font-medium text-accent hover:underline">
            {on ? "Change Schedule" : "Schedule Scans"}
          </button>
        )}
      </p>
      {on && plan.note && (
        <p className="text-warning">
          Not scanned when it was due <TimeAgo value={plan.note_at} />: {plan.note}
        </p>
      )}
      {editing && <ScheduleForm cluster={cluster} name={name} plan={plan} onClose={() => setEditing(false)} />}
    </div>
  );
}

function ScheduleForm({ cluster, name, plan, onClose }: { cluster: string; name: string; plan: ScanPlan; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [draft, setDraft] = useState<ScanPlan>({
    mode: plan.mode === "off" ? "daily" : plan.mode,
    every: plan.every,
    hour: plan.hour,
    weekday: plan.weekday,
    timezone: plan.mode === "off" ? Intl.DateTimeFormat().resolvedOptions().timeZone : plan.timezone,
  });
  const set = (patch: Partial<ScanPlan>) => setDraft({ ...draft, ...patch });
  const zones = [...new Set([draft.timezone, "UTC", ...Intl.supportedValuesOf("timeZone")])];
  const save = useMutation({
    mutationFn: () => api.saveSecuritySchedule(cluster, draft),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["security-status", cluster] });
      toast(draft.mode === "off" ? "Scheduled scans turned off" : "Schedule saved");
      onClose();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const timed = draft.mode === "daily" || draft.mode === "weekly";
  return (
    <Modal title="Scheduled Scans" description={`When KubeiQ scans ${name} by itself`} onClose={onClose}>
      <form onSubmit={submit} className="flex flex-col gap-5 p-5">
        <div role="radiogroup" aria-label="How often" className="flex flex-wrap gap-2">
          {MODES.map(([mode, label]) => (
            <Choice key={mode} selected={draft.mode === mode} onSelect={() => set({ mode })}>
              {label}
            </Choice>
          ))}
        </div>
        {draft.mode === "hours" && (
          <Field label="Hours between scans" hint="From 1 to 168. The first one starts within half an hour">
            <input className={input} type="number" min={1} max={168} required value={draft.every || ""} onChange={(e) => set({ every: Number(e.target.value) })} />
          </Field>
        )}
        {timed && (
          <div className="grid gap-4 sm:grid-cols-2">
            {draft.mode === "weekly" && (
              <Field label="Day">
                <select className={input} value={draft.weekday} onChange={(e) => set({ weekday: Number(e.target.value) })}>
                  {DAYS.map((day, i) => (
                    <option key={day} value={i}>
                      {day}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            <Field label="Time">
              <select className={input} value={draft.hour} onChange={(e) => set({ hour: Number(e.target.value) })}>
                {Array.from({ length: 24 }, (_, hour) => (
                  <option key={hour} value={hour}>
                    {hourText(hour)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Time zone">
              <select className={input} value={draft.timezone} onChange={(e) => set({ timezone: e.target.value })}>
                {zones.map((zone) => (
                  <option key={zone}>{zone}</option>
                ))}
              </select>
            </Field>
          </div>
        )}
        {draft.mode !== "off" && (
          <p className="text-[13px] text-subtle">
            {timed && "Each cluster starts within half an hour after that time, so they do not all scan together. "}A scan that was missed while KubeiQ was off
            is made up for once. New critical findings go to your notification channels, one message for each scan.
          </p>
        )}
        {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className={secondaryButton} onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={primaryButton} disabled={save.isPending}>
            {save.isPending ? "Saving" : "Save"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
