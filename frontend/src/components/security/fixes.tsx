"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Modal } from "@/components/dialog";
import { SeverityPill, targetLabel } from "@/components/security/shared";
import { Field, input, primaryButton, secondaryButton, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { useMe } from "@/hooks/use-me";
import { decisions, type Digest, type FixGroup } from "@/lib/security-decisions";
import { exactTime } from "@/lib/time";

const FIVE = 5;
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const hourText = (hour: number) => `${String(hour).padStart(2, "0")}:00`;
const plural = (n: number, one: string, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;

function closes(group: FixGroup): string {
  const worst = (["critical", "high"] as const).filter((s) => group.severities[s]).map((s) => `${group.severities[s]} ${s}`);
  const tail = worst.length ? `, ${worst.join(" and ")}` : "";
  if (group.kind === "image") return `Closes ${plural(group.closes, "vulnerability", "vulnerabilities")} with a fix${tail}`;
  return group.closes === 1 ? "One object" : `The same change on ${group.closes} objects${tail}`;
}

function where(group: FixGroup): string {
  const names = group.targets.slice(0, 3).map((t) => `${t.kind} ${targetLabel(t)}`);
  const left = group.targets_total - names.length;
  const said = names.join(", ") + (left > 0 ? ` and ${left} more` : "");
  return group.kind === "image" ? (said ? `Used by ${said}` : "") : said;
}

/**
 * The five fixes that close the most, worked out from the scan without a model: an image update
 * that closes many CVEs, or one setting repeated on many workloads. The weekly digest sends the
 * same list.
 */
export function FixTheseFirst({ cluster, onOpenFinding, onTab }: { cluster: string; onOpenFinding: (key: string) => void; onTab: (hash: string) => void }) {
  const data = useQuery({ queryKey: ["security-fixes", cluster], queryFn: () => decisions.fixes(cluster) });
  const admin = useMe().data?.role === "admin";
  const [all, setAll] = useState(false);
  const groups = data.data ?? [];
  const shown = all ? groups : groups.slice(0, FIVE);
  return (
    <section className="flex flex-col rounded-lg border border-border">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 px-4 py-3">
        <h2 className="font-semibold">Fix These First</h2>
        <span className="text-xs text-subtle">Ranked by what each fix closes</span>
      </div>
      <ol className="flex flex-col border-t border-border">
        {data.isPending && <li className="px-4 py-3 text-sm text-muted">Working out the fixes</li>}
        {data.error && <li className="px-4 py-3 text-sm text-danger">{data.error.message}</li>}
        {data.data && groups.length === 0 && <li className="px-4 py-3 text-sm text-muted">Nothing open to fix</li>}
        {shown.map((g, i) => (
          <li key={g.key} className="border-t border-border/70 first:border-t-0">
            <button
              type="button"
              onClick={() => (g.kind === "image" ? onTab("vulnerabilities") : g.finding && onOpenFinding(g.finding))}
              className="grid w-full grid-cols-[1.25rem_minmax(0,1fr)] items-start gap-x-3 px-4 py-3 text-left hover:bg-surface"
            >
              <span className="pt-0.5 text-sm font-semibold tabular-nums text-subtle">{i + 1}</span>
              <span className="flex min-w-0 flex-col gap-1">
                <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                  <SeverityPill severity={g.severity} />
                  <span className="min-w-0 truncate text-sm font-medium">
                    {g.kind === "image" ? (
                      <>
                        Update the image <span className="font-mono text-[13px]">{g.image}</span>
                      </>
                    ) : (
                      g.title
                    )}
                  </span>
                </span>
                <span className="text-sm text-muted">{closes(g)}</span>
                {g.kind === "image" && g.packages.length > 0 && (
                  <span className="truncate font-mono text-xs text-subtle">
                    {g.packages
                      .slice(0, 3)
                      .map((p) => `${p.package} ${p.installed} → ${p.fixed}`)
                      .join(" · ")}
                  </span>
                )}
                {where(g) && <span className="truncate text-xs text-subtle">{where(g)}</span>}
              </span>
            </button>
          </li>
        ))}
      </ol>
      {(groups.length > FIVE || admin) && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t border-border px-4 py-2.5 text-sm">
          {groups.length > FIVE ? (
            <button type="button" onClick={() => setAll(!all)} className="text-accent hover:underline">
              {all ? "Show the first five" : `Show all ${groups.length}`}
            </button>
          ) : (
            <span />
          )}
          {admin && <DigestLine />}
        </div>
      )}
    </section>
  );
}

/** Whether the list above is also sent once a week, and when. For admins. */
function DigestLine() {
  const [editing, setEditing] = useState(false);
  const data = useQuery({ queryKey: ["security-digest"], queryFn: decisions.digest });
  const digest = data.data;
  if (!digest) return null;
  return (
    <span className="flex flex-wrap items-baseline gap-x-3 text-muted">
      {digest.enabled ? (
        <span>
          Sent every {DAYS[digest.weekday]} at {hourText(digest.hour)} ({digest.timezone})
        </span>
      ) : (
        <span>Not sent as a weekly digest</span>
      )}
      <button type="button" onClick={() => setEditing(true)} className="font-medium text-accent hover:underline">
        {digest.enabled ? "Change" : "Send Weekly"}
      </button>
      {editing && <DigestForm digest={digest} onClose={() => setEditing(false)} />}
    </span>
  );
}

function DigestForm({ digest, onClose }: { digest: Digest; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [draft, setDraft] = useState({
    enabled: true,
    weekday: digest.weekday,
    hour: digest.hour,
    timezone: digest.enabled || digest.next_run_at ? digest.timezone : Intl.DateTimeFormat().resolvedOptions().timeZone,
  });
  const [on, setOn] = useState(true); // opened to turn it on, or to change when: off is one click
  const zones = [...new Set([draft.timezone, "UTC", ...Intl.supportedValuesOf("timeZone")])];
  const save = useMutation({
    mutationFn: () => decisions.saveDigest({ ...draft, enabled: on }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["security-digest"] });
      void queryClient.invalidateQueries({ queryKey: ["notifications"] });
      toast(on ? "Weekly digest saved" : "Weekly digest turned off");
      onClose();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  return (
    <Modal title="Weekly Digest" description="The five fixes that close the most, for each cluster, once a week" onClose={onClose}>
      <form onSubmit={submit} className="flex flex-col gap-5 p-5">
        <Switch checked={on} onChange={setOn} label="Send the weekly digest" />
        {on && (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Day">
              <select className={input} value={draft.weekday} onChange={(e) => setDraft({ ...draft, weekday: Number(e.target.value) })}>
                {DAYS.map((name, i) => (
                  <option key={name} value={i}>
                    {name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Time">
              <select className={input} value={draft.hour} onChange={(e) => setDraft({ ...draft, hour: Number(e.target.value) })}>
                {Array.from({ length: 24 }, (_, hour) => (
                  <option key={hour} value={hour}>
                    {hourText(hour)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Time zone">
              <select className={input} value={draft.timezone} onChange={(e) => setDraft({ ...draft, timezone: e.target.value })}>
                {zones.map((zone) => (
                  <option key={zone}>{zone}</option>
                ))}
              </select>
            </Field>
          </div>
        )}
        <p className="text-[13px] text-subtle">
          One message for each cluster that was scanned in the last two weeks, to the channels its alerts go to. What was accepted is left out. It needs no AI model.
          {on && digest.channels === 0 && <span className="text-warning"> No notification channel is set up yet, so nothing is sent until you add one in Settings.</span>}
          {digest.last_sent_at && ` Last sent ${exactTime(digest.last_sent_at)}.`}
        </p>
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
