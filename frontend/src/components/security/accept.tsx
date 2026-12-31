"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Modal } from "@/components/dialog";
import { SeverityPill, targetLabel } from "@/components/security/shared";
import { Choice, dangerAction, Field, input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { useMayAccept } from "@/hooks/use-may-accept";
import { useMe } from "@/hooks/use-me";
import type { SecurityAccepted, SecurityFinding, SecurityVulnerability } from "@/lib/api";
import { decisions, RESULT_KEYS, type AcceptBody, type Acceptance } from "@/lib/security-decisions";

const DAYS = [30, 90, 180];
const MOST = 365;
const day = (value: string | Date) => new Date(value).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
const inDays = (days: number) => new Date(Date.now() + days * 86_400_000);
const dateValue = (date: Date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;

function useRefresh(cluster: string) {
  const queryClient = useQueryClient();
  return () => {
    for (const key of RESULT_KEYS) void queryClient.invalidateQueries({ queryKey: [key, cluster] });
  };
}

/** Marks a result someone accepted. It stays in the list. */
export function AcceptedTag({ accepted }: { accepted: SecurityAccepted }) {
  return (
    <span
      title={`Accepted by ${accepted.by} until ${day(accepted.until)}: ${accepted.reason}`}
      className="inline-flex h-5 w-fit shrink-0 items-center rounded px-1.5 text-xs font-medium text-muted ring-1 ring-inset ring-border"
    >
      Accepted until {day(accepted.until)}
    </span>
  );
}

export type AcceptSubject = { finding: SecurityFinding } | { vulnerability: SecurityVulnerability };

/**
 * Accept a finding or a vulnerability until a date, with a reason. Nothing is hidden: it leaves
 * the open count and stays listed under Accepted, and it is open again when the date passes.
 */
export function AcceptForm({ cluster, subject, onClose, onAccepted }: { cluster: string; subject: AcceptSubject; onClose: () => void; onAccepted?: () => void }) {
  const allowed = useMayAccept();
  // Every object of a namespace, those created later too, is an admin's decision.
  const admin = useMe().data?.role === "admin";
  const toast = useToast();
  const refresh = useRefresh(cluster);
  const finding = "finding" in subject ? subject.finding : null;
  const vulnerability = "vulnerability" in subject ? subject.vulnerability : null;
  const [reason, setReason] = useState("");
  const [until, setUntil] = useState(dateValue(inDays(90)));
  // A finding: this object, or its whole namespace. A vulnerability: the cluster, or one namespace.
  const namespaces = vulnerability ? [...new Set(vulnerability.workloads.map((w) => w.namespace).filter((n): n is string => Boolean(n)))].sort() : [];
  const everywhere = allowed(cluster, null);
  const [where, setWhere] = useState<string>(vulnerability ? (everywhere ? "" : (namespaces.find((n) => allowed(cluster, n)) ?? "")) : "object");
  const save = useMutation({
    mutationFn: () => {
      const common = { reason: reason.trim(), expires_at: new Date(`${until}T23:59:59`).toISOString() };
      const body: AcceptBody = finding
        ? { ...common, kind: "finding", key: finding.key, whole_namespace: where === "namespace" }
        : { ...common, kind: "vulnerability", vulnerability: vulnerability!.id, image: vulnerability!.image, namespace: where || null };
      return decisions.accept(cluster, body);
    },
    onSuccess: (made) => {
      refresh();
      toast(`Accepted until ${day(made.until)}`);
      onClose();
      onAccepted?.();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const title = finding ? finding.title : `${vulnerability!.id} in ${vulnerability!.package}`;
  return (
    <Modal title="Accept This Risk" description={title} onClose={onClose}>
      <form onSubmit={submit} className="flex flex-col gap-5 p-5">
        <p className="text-sm leading-relaxed text-muted">
          It leaves the open count and the messages, and stays listed under Accepted with your name and reason. When the date passes it is open again. It comes back
          sooner if it gets more severe.
        </p>
        {admin && finding && finding.target.namespace && finding.target.kind !== "Namespace" && (
          <div className="flex flex-col gap-2">
            <span className="text-sm font-medium">Where</span>
            <div role="radiogroup" aria-label="Where" className="flex flex-wrap gap-2">
              <Choice selected={where === "object"} onSelect={() => setWhere("object")}>
                {finding.target.kind} {finding.target.name}
              </Choice>
              <Choice selected={where === "namespace"} onSelect={() => setWhere("namespace")}>
                Every object in {finding.target.namespace}
              </Choice>
            </div>
          </div>
        )}
        {vulnerability && (
          <Field label="Where" hint="It holds for this image in every version, until the date">
            <select className={input} value={where} onChange={(e) => setWhere(e.target.value)}>
              {everywhere && <option value="">Wherever it runs in this cluster</option>}
              {namespaces
                .filter((n) => allowed(cluster, n))
                .map((n) => (
                  <option key={n} value={n}>
                    Only in {n}
                  </option>
                ))}
            </select>
          </Field>
        )}
        <Field label="Reason" hint="Others read this when they ask why it is still there">
          <textarea
            className={`${input} h-24 py-2`}
            required
            minLength={3}
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="The port is closed at the load balancer; removed with the move to v2"
          />
        </Field>
        <div className="flex flex-col gap-2">
          <span className="text-sm font-medium">Until</span>
          <div className="flex flex-wrap items-center gap-2">
            {DAYS.map((days) => (
              <Choice key={days} selected={until === dateValue(inDays(days))} onSelect={() => setUntil(dateValue(inDays(days)))}>
                {days} days
              </Choice>
            ))}
            <input
              type="date"
              aria-label="Until"
              required
              className={`${input} w-44`}
              min={dateValue(inDays(1))}
              max={dateValue(inDays(MOST - 1))}
              value={until}
              onChange={(e) => setUntil(e.target.value)}
            />
          </div>
          <span className="text-[13px] text-subtle">A year at most. Accept it again then, if it still holds</span>
        </div>
        {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className={secondaryButton} onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={primaryButton} disabled={save.isPending || (Boolean(vulnerability) && !everywhere && !where)}>
            {save.isPending ? "Saving" : "Accept"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Who accepted it, why and until when, with a way to end it for those who may. */
export function AcceptedNote({ cluster, accepted, namespace, onEnded }: { cluster: string; accepted: SecurityAccepted; namespace: string | null; onEnded?: () => void }) {
  const allowed = useMayAccept();
  const refresh = useRefresh(cluster);
  const end = useMutation({
    mutationFn: () => decisions.end(cluster, accepted.id),
    onSuccess: () => {
      refresh();
      onEnded?.();
    },
  });
  const mayEnd = allowed(cluster, namespace);
  return (
    <section className="flex flex-col gap-1.5 rounded-lg bg-surface px-4 py-3">
      <h3 className="text-sm font-semibold">
        Accepted until {day(accepted.until)}
        {accepted.scope === "namespace" && namespace ? `, for every object in ${namespace}` : ""}
      </h3>
      <p className="leading-relaxed text-muted">{accepted.reason}</p>
      <p className="flex flex-wrap items-center gap-x-3 text-xs text-subtle">
        <span>
          By {accepted.by} on {day(accepted.at)}
        </span>
        {mayEnd && (
          <button type="button" onClick={() => end.mutate()} disabled={end.isPending} className={dangerAction}>
            {end.isPending ? "Ending" : "End now"}
          </button>
        )}
      </p>
      {end.error && <p className="text-sm text-danger">{end.error.message}</p>}
    </section>
  );
}

const STATE: Record<Acceptance["state"], string> = { active: "Active", expired: "Expired", ended: "Ended early" };

/** Every acceptance of this cluster: the active ones first, then those that ended. */
export function AcceptedView({ cluster }: { cluster: string }) {
  const allowed = useMayAccept();
  const refresh = useRefresh(cluster);
  const data = useQuery({ queryKey: ["security-acceptances", cluster], queryFn: () => decisions.acceptances(cluster) });
  const end = useMutation({ mutationFn: (id: string) => decisions.end(cluster, id), onSuccess: refresh });
  if (data.isPending) return <SkeletonRows rows={4} />;
  if (data.error) return <ErrorState title="The accepted risks did not load" error={data.error} onRetry={() => data.refetch()} />;
  const rows = data.data;
  if (rows.length === 0)
    return (
      <EmptyState
        title="Nothing Accepted"
        text="Open a finding or a vulnerability and select Accept to say why it stays, and until when. It leaves the open count and is listed here."
      />
    );
  const active = rows.filter((a) => a.state === "active");
  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted">
        {active.length} active, covering {active.reduce((n, a) => n + a.covers, 0)} results of the last scan. They are left out of the open counts and are open again
        when their date passes.
      </p>
      {end.error && <p className="text-sm text-danger">{end.error.message}</p>}
      <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
        {rows.map((a) => (
          <li key={a.id} className={`flex flex-col gap-1.5 border-t border-border/70 px-4 py-3 first:border-t-0 ${a.state === "active" ? "" : "opacity-70"}`}>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <SeverityPill severity={a.severity} />
              <span className="min-w-0 flex-1 basis-60 truncate text-sm font-medium" title={a.title}>
                {a.kind === "vulnerability" ? a.vulnerability : a.title}
              </span>
              <span className={`text-xs font-medium ${a.state === "active" ? "text-fg" : "text-subtle"}`}>
                {a.state === "active" ? `Until ${day(a.until)}` : `${STATE[a.state]} ${day(a.ended_at ?? a.until)}`}
              </span>
            </div>
            <p className="min-w-0 break-all font-mono text-xs text-subtle">
              {a.kind === "vulnerability"
                ? `${a.image}${a.namespace ? `, in ${a.namespace}` : ", wherever it runs"}`
                : a.target
                  ? `${a.target.kind}/${targetLabel(a.target)}`
                  : `Every object in ${a.namespace}`}
            </p>
            <p className="text-sm leading-relaxed text-muted">{a.reason}</p>
            <p className="flex flex-wrap items-center gap-x-3 text-xs text-subtle">
              <span>
                By {a.by} on {day(a.at)}
                {a.state === "ended" && a.ended_by ? `, ended by ${a.ended_by}` : ""}
              </span>
              {a.state === "active" && <span>{a.covers === 0 ? "Covers nothing in the last scan" : `Covers ${a.covers} ${a.covers === 1 ? "result" : "results"}`}</span>}
              {a.state === "active" && allowed(cluster, a.namespace) && (
                <button type="button" onClick={() => end.mutate(a.id)} disabled={end.isPending} className={dangerAction}>
                  End now
                </button>
              )}
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
}
