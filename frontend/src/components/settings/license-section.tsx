"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, primaryButton, QueryState, Section, secondaryButton, textAction } from "@/components/settings/fields";
import { usePlans } from "@/components/settings/plan-usage";
import { useToast } from "@/components/toast";
import { useMe } from "@/hooks/use-me";
import { api, atLimit, type License, type Plan, type PlanInfo, type PlanLimits, type Usage } from "@/lib/api";

const count = (most: number | null, one: string, many: string) => (most === null ? `Unlimited ${many}` : `${most} ${most === 1 ? one : many}`);
const room = (limits: PlanLimits) => `${count(limits.projects, "project", "projects")}, ${count(limits.clusters, "cluster", "clusters").toLowerCase()}`;

const STATES: Record<License["state"], [label: string, tone: string]> = {
  active: ["Active", "bg-accent/10 text-healthy"],
  grace: ["Ended, still on", "bg-warning-soft text-warning"],
  expired: ["Ended", "bg-danger-soft text-danger"],
  invalid: ["Not usable", "bg-danger-soft text-danger"],
};

/** "2027-12-31" is a calendar day, not a moment: format it without moving it to another zone. */
const day = (value: string) =>
  new Date(`${value}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });

/** Settings › License: the plan, its limits and usage, the license key, and where to ask for more. */
export function LicenseSection() {
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const p = plan.data;
  return (
    <Section id="license" title="License" description="Your plan and what it includes">
      <QueryState query={plan} rows={5} title="The plan did not load" />
      {p && (
        <div className="flex flex-col gap-6">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <span className="flex items-baseline gap-3">
              <span className="text-2xl font-semibold capitalize">{p.plan}</span>
              <span className="text-sm text-muted">plan</span>
            </span>
            {p.license && (
              <span className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${STATES[p.license.state][1]}`}>
                {STATES[p.license.state][0]}
              </span>
            )}
          </div>
          {p.license?.notice && (
            <p role="status" className="rounded-lg border border-warning/40 bg-warning-soft px-3 py-2.5 text-sm">
              {p.license.notice}
            </p>
          )}
          <div className="grid gap-4 sm:grid-cols-3">
            <Meter label="Users" {...p.users} />
            <Meter label="Projects" {...p.projects} />
            <Meter label="Clusters" {...p.clusters} />
          </div>
          <LicenseKey plan={p} />
          <LargerPlans current={p.plan} onSale={p.accepts_keys} />
        </div>
      )}
    </Section>
  );
}

/**
 * What the plans above this one add, from the list the server checks. Nothing when this is the
 * largest plan. A description with one link to the prices: no button, no countdown.
 */
function LargerPlans({ current, onSale }: { current: string; onSale: boolean }) {
  const plans = usePlans();
  if (!plans.data) return null;
  const all = plans.data.plans;
  const larger = all.slice(all.findIndex((plan) => plan.name === current) + 1);
  if (larger.length === 0) return null;
  return (
    <div className="flex flex-col gap-4 border-t border-border pt-5">
      <span className="text-sm font-medium">What a Larger Plan Adds</span>
      <div className="grid gap-4 sm:grid-cols-2">
        {larger.map((plan) => (
          <PlanCard key={plan.id} plan={plan} />
        ))}
      </div>
      <p className="text-[13px] text-subtle">
        Every product, alerts, the assistant and the activity log are in every plan, and no plan limits users.{" "}
        {!onSale && "This version takes no license keys yet: paid plans start with the first one that does. "}
        <a href={plans.data.pricing_url} target="_blank" rel="noreferrer" className="font-medium text-accent hover:underline">
          See Plans and Prices
        </a>
      </p>
    </div>
  );
}

function PlanCard({ plan }: { plan: PlanInfo }) {
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-bg p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="font-semibold">{plan.name}</span>
        <span className="text-sm tabular-nums text-muted">{plan.price}</span>
      </div>
      <p className="text-[13px] text-muted">{plan.billing}</p>
      <ul className="flex flex-col gap-1.5 text-sm">
        <li>{room(plan.limits)}</li>
        {plan.features.map((feature) => (
          <li key={feature.id}>
            {feature.name}
            {feature.planned && <span className="text-subtle"> · planned</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Meter({ label, used, max }: Usage & { label: string }) {
  const full = atLimit({ used, max });
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex justify-between text-sm">
        <span className="text-muted">{label}</span>
        <span className="tabular-nums">{max === null ? used : `${used} of ${max}`}</span>
      </div>
      {max === null ? (
        <span className="text-xs text-subtle">Unlimited</span>
      ) : (
        <span role="img" aria-label={`${label}: ${used} of ${max}${full ? ", limit reached" : ""}`} className="h-1.5 overflow-hidden rounded-full bg-surface-2">
          <span className="block h-full rounded-full bg-accent" style={{ width: `${Math.min(100, (100 * used) / Math.max(1, max))}%` }} />
        </span>
      )}
      {/* Not a warning: a free install always has its one project, and nothing stops working. */}
      {full && <span className="text-xs text-subtle">{used > (max ?? 0) ? "Over the limit. Everything keeps working" : "Limit reached"}</span>}
    </div>
  );
}

/** The key in use and the form to add or replace it. The key itself is never shown again. */
function LicenseKey({ plan }: { plan: Plan }) {
  const { license } = plan;
  const hosted = useMe().data?.hosted;
  const [replacing, setReplacing] = useState(false);
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const refresh = () => {
    for (const key of [["plan"], ["users"]]) queryClient.invalidateQueries({ queryKey: key });
  };
  const remove = useMutation({
    mutationFn: api.removeLicense,
    onSuccess: () => {
      toast("License key removed");
      refresh();
    },
  });
  // Nothing to show or do: this version takes no license keys, or the plan comes with KubeiQ Cloud.
  if (hosted || (!license && !plan.accepts_keys)) return null;
  const saved = license?.source === "settings";
  const facts: [string, string | null | undefined][] = [
    ["Customer", license?.customer],
    ["License", license?.plan && `${license.plan}, ${license.id}`],
    [license?.state === "active" ? "Valid until" : "Ended on", license?.expires && day(license.expires)],
    ["Key", license && `${license.key_hint ? `Ends in ${license.key_hint}` : "Unreadable"}${saved ? "" : ", from KUBEIQ_LICENSE_KEY"}`],
  ];
  const askRemove = async () => {
    if (
      await confirm({
        title: "Remove the license key?",
        text: "The Free limits apply again. Nothing is deleted and everyone keeps their access; only adding more than Free allows is refused",
        action: "Remove",
        danger: true,
      })
    )
      remove.mutate();
  };
  return (
    <div className="flex flex-col gap-4 border-t border-border pt-5">
      <span className="text-sm font-medium">License Key</span>
      {license && (
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
          {facts.map(
            ([name, value]) =>
              value && (
                <div key={name} className="contents">
                  <dt className="text-muted">{name}</dt>
                  <dd className="break-words">{value}</dd>
                </div>
              ),
          )}
        </dl>
      )}
      {license && !replacing ? (
        <div className="flex flex-wrap items-center gap-4">
          {plan.accepts_keys && (
            <button type="button" className={secondaryButton} onClick={() => setReplacing(true)}>
              {saved ? "Replace Key" : "Add a Key"}
            </button>
          )}
          {saved && (
            <button type="button" className={dangerAction} disabled={remove.isPending} onClick={askRemove}>
              Remove
            </button>
          )}
          {remove.error && <span className="text-sm text-danger">{(remove.error as Error).message}</span>}
        </div>
      ) : (
        <KeyForm
          onSaved={() => {
            setReplacing(false);
            refresh();
          }}
          onCancel={license ? () => setReplacing(false) : undefined}
        />
      )}
    </div>
  );
}

function KeyForm({ onSaved, onCancel }: { onSaved: () => void; onCancel?: () => void }) {
  const [key, setKey] = useState("");
  const toast = useToast();
  const save = useMutation({
    mutationFn: () => api.saveLicense(key),
    onSuccess: (license) => {
      setKey("");
      toast(`${license.plan} license added`);
      onSaved();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-4">
      <Field label="New license key" hint="Checked on this server and saved encrypted. KubeiQ never sends it anywhere">
        <textarea
          className="min-h-24 w-full resize-y rounded-lg border border-control bg-bg px-3 py-2 font-mono text-[13px] text-fg transition-colors placeholder:text-subtle focus:border-accent"
          value={key}
          onChange={(e) => setKey(e.target.value)}
          placeholder="kql1...."
          spellCheck={false}
          autoCapitalize="none"
          autoComplete="off"
        />
      </Field>
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {(save.error as Error).message}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-4">
        <button type="submit" className={primaryButton} disabled={!key.trim() || save.isPending}>
          {save.isPending ? "Checking" : "Add License"}
        </button>
        {onCancel && (
          <button type="button" className={textAction} onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
