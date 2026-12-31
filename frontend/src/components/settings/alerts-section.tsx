"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";

import { useConfirm } from "@/components/dialog";
import { Choice, dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, Switch, textAction } from "@/components/settings/fields";
import { SecretOnce } from "@/components/settings/secret-once";
import { ProductLink } from "@/components/shared/product-link";
import { useToast } from "@/components/toast";
import { CodeBlock, Dot, Preview, TimeAgo } from "@/components/ui";
import { useClusterName } from "@/hooks/use-cluster-name";
import { useProducts } from "@/hooks/use-products";
import { api, apiOrigin, type AlertMapping, type AlertRule, type AlertSender, type AlertSource, type AlertSourceInput, type SourceAlert } from "@/lib/api";

const KEY = ["alert-sources"];
const SENDERS: Record<AlertSender, string> = {
  alertmanager: "Alertmanager",
  grafana: "Grafana Alerting",
  pagerduty: "PagerDuty",
  incidentio: "incident.io",
  rootly: "Rootly",
  jsm: "Jira Service Management",
  betterstack: "Better Stack",
  opsgenie: "Opsgenie",
  falco: "Falco",
};
// Tools that sign what they send, and where each shows the secret it signs with.
const SIGNING: Partial<Record<AlertSender, string>> = {
  pagerduty: "PagerDuty shows it once, when you add the webhook",
  grafana: "The secret you typed under HMAC Signature in the contact point",
  incidentio: "The signing secret of the webhook endpoint in incident.io. It starts with whsec_",
  rootly: "The secret of the webhook endpoint in Rootly",
};
// These cannot be relied on to send KubeiQ's secret, so their signature stands in for it.
const SIGNATURE_ONLY: AlertSender[] = ["incidentio", "rootly"];
// Written from each tool's documentation, and not yet tried with a real account of it.
const NEW_SENDERS: AlertSender[] = ["grafana", "incidentio", "rootly", "jsm", "betterstack"];
const list = (text: string) => text.split(",").map((part) => part.trim()).filter(Boolean);

/** Settings › Alert Intake: which tools may send alerts, and what became of those alerts. */
export function AlertsSection() {
  const queryClient = useQueryClient();
  const sources = useQuery({ queryKey: KEY, queryFn: api.alertSources, refetchInterval: 30_000 });
  const [adding, setAdding] = useState(false);
  // The source whose secret was just made: shown once, above its setup.
  const [created, setCreated] = useState<AlertSource | null>(null);
  const fresh = (source: AlertSource) => {
    setCreated(source);
    setAdding(false);
    queryClient.invalidateQueries({ queryKey: KEY });
  };
  const { has } = useProducts();
  const description = [
    has("doctor")
      ? "Alerts from the tools you already use start an investigation of the workload they are about. Alerts about the same problem share one. The diagnosis shows on Overview and in Cluster Doctor"
      : "Alerts from the tools you already use are listed here. Cluster Doctor is not turned on, so KubeiQ does not look for their cause",
    has("security") ? "Alerts from Falco show in Cluster Security, under Runtime" : "Alerts from Falco are listed here too",
  ].join(". ");
  return (
    <Section
      id="alerts"
      title="Alert Intake"
      description={description}
    >
      <div className="flex flex-col gap-6">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-sm font-medium">Alert Sources</h2>
          {sources.data && !adding && (
            <button type="button" className={secondaryButton} onClick={() => setAdding(true)}>
              Add Source
            </button>
          )}
        </div>
        <QueryState query={sources} rows={3} title="The alert sources did not load" />
        {sources.data?.length === 0 && !adding && (
          <p className="text-sm text-muted">No sources yet. Add one for each tool that sends you alerts</p>
        )}
        {adding && <SourceForm onDone={(source) => (source ? fresh(source) : setAdding(false))} />}
        {sources.data && sources.data.length > 0 && (
          <ul className="flex flex-col gap-3">
            {sources.data.map((source) => (
              <SourceCard
                key={source.id}
                source={source}
                secret={created?.id === source.id ? created.secret : undefined}
                onSecret={fresh}
              />
            ))}
          </ul>
        )}
        <Posting />
      </div>
    </Section>
  );
}

/** Whether diagnoses also go to the channels: one switch, under Notifications. */
function Posting() {
  const notifications = useQuery({ queryKey: ["notifications"], queryFn: api.notifications });
  const doctor = useProducts().has("doctor");
  if (!notifications.data || !doctor) return null;
  const on = notifications.data.rules.enabled.includes("alert.diagnosed");
  const channels = notifications.data.channels.filter((c) => c.enabled).length;
  return (
    <p className="border-t border-border pt-4 text-sm text-muted">
      {on
        ? channels
          ? "Diagnoses are also posted to your notification channels, once per workload. "
          : "Posting diagnoses is on, but there is no notification channel to post them to. "
        : "Diagnoses are not posted to your notification channels. "}
      <Link href="/settings#notifications" className="font-medium text-accent hover:underline">
        Change in Notifications
      </Link>
    </p>
  );
}

type Panel = "alerts" | "setup" | "edit" | null;

function SourceCard({ source, secret, onSecret }: { source: AlertSource; secret?: string; onSecret: (source: AlertSource) => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const nameOf = useClusterName();
  const [picked, setPicked] = useState<Panel>(null);
  const panel = picked ?? (secret ? "setup" : null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: KEY });
  const failed = (error: Error) => toast.error(error.message);
  const toggle = useMutation({
    mutationFn: () => api.saveAlertSource(source.id, { ...inputOf(source), enabled: !source.enabled }),
    onSuccess: () => toast(source.enabled ? `${source.name} paused` : `${source.name} resumed`),
    onError: failed,
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: () => api.deleteAlertSource(source.id),
    onSuccess: () => toast("Alert source removed"),
    onError: failed,
    onSettled: refresh,
  });
  const show = (next: Panel) => setPicked(panel === next ? null : next);
  const tab = (id: Exclude<Panel, null>, label: string) => (
    <button type="button" aria-expanded={panel === id} className={`${textAction} ${panel === id ? "font-medium !text-fg" : ""}`} onClick={() => show(id)}>
      {label}
    </button>
  );
  const covers = source.scopes.map((s) => `${nameOf(s.cluster_id)}${s.namespaces.length ? ` (${s.namespaces.join(", ")})` : ""}`).join(", ");
  // A refusal matters until a delivery got through after it.
  const refusal = source.last_refused_at && (!source.last_used_at || source.last_refused_at >= source.last_used_at) ? source.last_refusal : null;

  return (
    <li className="flex flex-col gap-2 rounded-lg border border-border bg-bg px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
        <span className="font-medium">{source.name}</span>
        <span className="text-xs text-subtle">{SENDERS[source.kind]}</span>
        {NEW_SENDERS.includes(source.kind) && <Preview />}
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1 sm:ml-auto">
          {tab("alerts", "Alerts")}
          {tab("setup", "Setup")}
          {tab("edit", "Edit")}
          <button type="button" className={textAction} disabled={toggle.isPending} onClick={() => toggle.mutate()}>
            {source.enabled ? "Pause" : "Resume"}
          </button>
          <button
            type="button"
            className={dangerAction}
            aria-label={`Remove ${source.name}`}
            disabled={remove.isPending}
            onClick={async () => {
              const text = "Its secret stops working right away, and its alerts are removed from KubeiQ. Investigations stay.";
              if (await confirm({ title: `Remove ${source.name}?`, text, action: "Remove" })) remove.mutate();
            }}
          >
            Remove
          </button>
        </span>
      </div>
      <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-[13px] text-subtle">
        <span className="break-words">{covers}</span>
        <span>{source.last_used_at ? <>Last alert <TimeAgo value={source.last_used_at} /></> : "Nothing received yet"}</span>
        {source.firing > 0 && <span>{source.kind !== "falco" ? `${source.firing} firing` : source.firing === 1 ? "1 alert" : `${source.firing} alerts`}</span>}
        {source.unmatched > 0 && <span className="text-warning">{source.unmatched} not matched</span>}
      </p>
      {!source.enabled && <p className="text-[13px] text-warning">Paused: alerts are accepted and dropped</p>}
      {source.kind === "pagerduty" && !source.signed && source.enabled && (
        <p className="text-[13px] text-warning">Signatures are not checked yet. Enter PagerDuty&apos;s signing secret under Edit</p>
      )}
      {SIGNATURE_ONLY.includes(source.kind) && !source.signed && source.enabled && (
        <p className="text-[13px] text-warning">Nothing can arrive yet. Enter the signing secret of {SENDERS[source.kind]} under Edit</p>
      )}
      {refusal && (
        <p className="break-words text-[13px] text-danger">
          Refused <TimeAgo value={source.last_refused_at} />: {refusal}
        </p>
      )}
      {panel === "alerts" && <SourceAlerts id={source.id} />}
      {panel === "setup" && <Setup source={source} secret={secret} onSecret={onSecret} />}
      {panel === "edit" && (
        <SourceForm
          source={source}
          onDone={(saved) => {
            if (saved) {
              toast("Alert source saved");
              refresh();
              queryClient.invalidateQueries({ queryKey: ["source-alerts", source.id] });
            }
            setPicked(null);
          }}
        />
      )}
    </li>
  );
}

const inputOf = (source: AlertSource): AlertSourceInput => ({
  name: source.name,
  kind: source.kind,
  scopes: source.scopes,
  mapping: source.mapping,
  use_model: source.use_model,
  enabled: source.enabled,
});

/* ---------- What came in ---------- */

function SourceAlerts({ id }: { id: string }) {
  const alerts = useQuery({ queryKey: ["source-alerts", id], queryFn: () => api.sourceAlerts(id), refetchInterval: 10_000 });
  return (
    <div className="border-t border-border pt-3">
      <QueryState query={alerts} rows={3} title="The alerts did not load" />
      {alerts.data?.length === 0 && <p className="text-sm text-muted">No alerts yet. They show up here a few seconds after your tool sends one</p>}
      <ul className="flex flex-col divide-y divide-border">
        {alerts.data?.map((alert) => (
          <AlertRow key={alert.id} alert={alert} />
        ))}
      </ul>
    </div>
  );
}

const WORKING = new Set(["received", "waiting", "investigating"]);
const CRITICAL = new Set(["critical", "high", "error", "page", "p1", "p2", "emergency", "alert"]);

function AlertRow({ alert }: { alert: SourceAlert }) {
  const nameOf = useClusterName();
  const about = alert.namespace ? [alert.target, `in ${alert.namespace}`, `on ${nameOf(alert.cluster_id)}`].filter(Boolean).join(" ") : null;
  const over = alert.status === "resolved";
  return (
    <li className="flex items-start gap-3 py-3 text-sm first:pt-0 last:pb-0">
      <span className="pt-1">
        <Dot tone={over ? "healthy" : CRITICAL.has(alert.severity ?? "") ? "critical" : "warning"} label={alert.runtime ? "Happened" : over ? "Resolved" : "Firing"} />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="break-words font-medium">{alert.title}</span>
        <span className="text-[13px] text-subtle">
          {alert.runtime ? "Last seen" : over ? "Resolved" : "Firing"} · <TimeAgo value={alert.last_seen} />
          {alert.count > 1 && ` · received ${alert.count} times`}
          {about && ` · ${about}`}
        </span>
        {WORKING.has(alert.state) ? (
          <span className="text-muted">Investigating</span>
        ) : alert.state === "diagnosed" ? (
          <>
            <span className="break-words text-muted">{alert.root_cause}</span>
            {alert.reason && <span className="break-words text-[13px] text-subtle">{alert.reason}</span>}
          </>
        ) : (
          <span className={`break-words ${alert.state === "unmatched" ? "text-warning" : alert.state === "failed" ? "text-danger" : "text-muted"}`}>{alert.reason}</span>
        )}
        {alert.state === "unmatched" && Object.keys(alert.labels).length > 0 && (
          <details className="text-[13px]">
            <summary className="cursor-pointer text-subtle hover:text-fg">Labels it carries</summary>
            <ul className="mt-1.5 flex flex-col gap-0.5 font-mono text-xs text-muted">
              {Object.entries(alert.labels).map(([label, value]) => (
                <li key={label} className="break-all">
                  {label}={value}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
      {alert.state === "recorded" && (
        <ProductLink href="/security#runtime" className="shrink-0 text-accent hover:underline">
          Open<span className="max-sm:sr-only"> Runtime</span>
        </ProductLink>
      )}
      {alert.investigation_id && !WORKING.has(alert.state) && (
        <ProductLink
          href={`/doctor?id=${alert.investigation_id}${alert.workload ? `&focus=${encodeURIComponent(alert.workload)}` : ""}`}
          className="shrink-0 text-accent hover:underline"
        >
          Open<span className="max-sm:sr-only"> {alert.state === "diagnosed" ? "Diagnosis" : "Scan"}</span>
        </ProductLink>
      )}
    </li>
  );
}

/* ---------- How to connect the tool ---------- */

function Setup({ source, secret, onSecret }: { source: AlertSource; secret?: string; onSecret: (source: AlertSource) => void }) {
  const confirm = useConfirm();
  const toast = useToast();
  const replace = useMutation({
    mutationFn: () => api.replaceAlertSecret(source.id),
    onSuccess: onSecret,
    onError: (error) => toast.error(error.message),
  });
  const origin = apiOrigin();
  const url = `${origin}/api/v1/alerts/${source.id}`;
  const value = secret ?? "<secret>";
  const header = `Bearer ${value}`;
  const open = origin.startsWith("http://") && !/^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:|$)/.test(origin);
  return (
    <div className="flex flex-col gap-4 border-t border-border pt-4">
      {secret && <SecretOnce key={secret} label={`The secret of ${source.name}. It is filled in below.`} value={secret} noun="secret" />}
      {source.kind === "alertmanager" && (
        <>
          <p className="text-sm text-muted">
            Add this to <code className="font-mono text-xs">alertmanager.yml</code>, with the route first in your list of routes, and reload Alertmanager. Your other receivers keep getting every alert.
          </p>
          <CodeBlock
            text={`route:
  routes:
    - receiver: kubeiq
      continue: true
receivers:
  - name: kubeiq
    webhook_configs:
      - url: ${url}
        send_resolved: true
        max_alerts: 100
        http_config:
          authorization:
            type: Bearer
            credentials: ${value}`}
          />
        </>
      )}
      {source.kind === "pagerduty" && (
        <Steps
          steps={[
            <>In PagerDuty, open <b>Integrations</b>, <b>Generic Webhooks (v3)</b> and add a webhook with this URL:</>,
            <CodeBlock key="url" text={url} className="whitespace-pre-wrap break-all" />,
            <>Pick the events <b>incident.triggered</b>, <b>incident.reopened</b> and <b>incident.resolved</b>, and add a custom header named <b>Authorization</b> with this value:</>,
            <CodeBlock key="header" text={header} className="whitespace-pre-wrap break-all" />,
            <>PagerDuty then shows its signing secret once. Enter it here under <b>Edit</b>, so KubeiQ can check that each request comes from PagerDuty.</>,
            <>
              PagerDuty sends an incident&apos;s title and service, not its labels. Put them in the title, for example <code className="font-mono text-xs">cluster=prod namespace=shop deployment=payment</code>, or add a rule for the service under <b>Edit</b>.
            </>,
          ]}
        />
      )}
      {source.kind === "opsgenie" && (
        <Steps
          steps={[
            <>In Opsgenie, add a <b>Webhook</b> integration with this URL:</>,
            <CodeBlock key="url" text={url} className="whitespace-pre-wrap break-all" />,
            <>Add a header named <b>Authorization</b> with this value:</>,
            <CodeBlock key="header" text={header} className="whitespace-pre-wrap break-all" />,
            <>Turn on sending the alert&apos;s description and details, and send at least the actions <b>Create</b> and <b>Close</b>. KubeiQ reads the cluster, namespace and workload from the details, the tags, the message and the description.</>,
          ]}
        />
      )}
      {source.kind === "grafana" && (
        <Steps
          steps={[
            <>In Grafana, open <b>Alerting</b>, <b>Contact points</b> and add one with the integration <b>Webhook</b> and this URL:</>,
            <CodeBlock key="url" text={url} className="whitespace-pre-wrap break-all" />,
            <>Under <b>Optional Webhook settings</b>, set <b>Authorization Header - Scheme</b> to <b>Bearer</b> and the credentials to this secret:</>,
            <CodeBlock key="secret" text={value} className="whitespace-pre-wrap break-all" />,
            <>Add the contact point to a notification policy. Alerts need the labels <b>namespace</b> and one of <b>deployment</b>, <b>statefulset</b> or <b>pod</b>, or a rule under <b>Edit</b>.</>,
            <>To have Grafana sign each delivery too, type a secret under <b>HMAC Signature</b>, leave its timestamp header empty, and enter the same secret here under <b>Edit</b>.</>,
          ]}
        />
      )}
      {source.kind === "incidentio" && (
        <Steps
          steps={[
            <>In incident.io, open <b>Settings</b>, <b>Webhooks</b> and add an endpoint with this URL:</>,
            <CodeBlock key="url" text={url} className="whitespace-pre-wrap break-all" />,
            <>Subscribe it to the public incident events <b>created</b>, <b>updated</b> and <b>status updated</b>, and to the public alert events <b>created</b> and <b>resolved</b> if you use incident.io alerts.</>,
            <>Copy the endpoint&apos;s <b>signing secret</b> and enter it here under <b>Edit</b>. KubeiQ takes a delivery only when its signature is right.</>,
            <>KubeiQ reads the cluster, namespace and workload from custom fields or alert attributes named <b>Cluster</b>, <b>Namespace</b> and <b>Deployment</b>, or from text such as <code className="font-mono text-xs">namespace=shop deployment=payment</code> in the name or summary. Private incidents carry no text and are left out.</>,
          ]}
        />
      )}
      {source.kind === "rootly" && (
        <Steps
          steps={[
            <>In Rootly, open <b>Configuration</b>, <b>Webhooks</b> and add an endpoint with this URL:</>,
            <CodeBlock key="url" text={url} className="whitespace-pre-wrap break-all" />,
            <>Pick the incident events <b>created</b>, <b>updated</b>, <b>mitigated</b>, <b>resolved</b> and <b>cancelled</b>, and the alert events if you use Rootly alerts.</>,
            <>Copy the endpoint&apos;s <b>secret</b> and enter it here under <b>Edit</b>. Rootly signs every delivery with it, and KubeiQ takes a delivery only when the signature is right.</>,
            <>KubeiQ reads the cluster, namespace and workload from the incident&apos;s <b>labels</b>, or from text such as <code className="font-mono text-xs">namespace=shop deployment=payment</code> in the title or summary. For a Rootly service, add a rule for the label <b>service</b> under <b>Edit</b>.</>,
          ]}
        />
      )}
      {source.kind === "jsm" && (
        <Steps
          steps={[
            <>In Jira Service Management, open your team&apos;s <b>Operations</b>, <b>Integrations</b> and add a <b>Webhook</b> integration with this URL:</>,
            <CodeBlock key="url" text={url} className="whitespace-pre-wrap break-all" />,
            <>Add a custom header named <b>Authorization</b> with this value:</>,
            <CodeBlock key="header" text={header} className="whitespace-pre-wrap break-all" />,
            <>Turn on sending the alert&apos;s description and details, and send at least the actions for an alert that is <b>created</b> and <b>closed</b>. KubeiQ reads the cluster, namespace and workload from the details, the tags, the message and the description, as it did with Opsgenie.</>,
          ]}
        />
      )}
      {source.kind === "betterstack" && (
        <Steps
          steps={[
            <>In Better Stack, open <b>Integrations</b>, <b>Exporting data</b> and add an <b>Outgoing webhook</b> for incidents with this URL:</>,
            <CodeBlock key="url" text={url} className="whitespace-pre-wrap break-all" />,
            <>Keep the default body, and add a header named <b>Authorization</b> with this value:</>,
            <CodeBlock key="header" text={header} className="whitespace-pre-wrap break-all" />,
            <>Better Stack watches addresses, not workloads. Add a rule under <b>Edit</b>: when the label <b>monitor</b> is the monitor&apos;s name, the alert is about a namespace or workload you choose. Metadata on the monitor named <b>namespace</b> or <b>deployment</b> works too.</>,
          ]}
        />
      )}
      {source.kind === "falco" && (
        <Steps
          steps={[
            <>KubeiQ takes Falco&apos;s alerts from <b>falcosidekick</b>, which you run next to Falco. KubeiQ installs neither. Add this to falcosidekick&apos;s <code className="font-mono text-xs">config.yaml</code>:</>,
            <CodeBlock
              key="config"
              text={`customfields:
  cluster: "<the cluster's name in KubeiQ>"
webhook:
  address: ${url}
  minimumpriority: warning
  customHeaders:
    Authorization: "${header}"`}
            />,
            <>With the Helm chart, the same goes under <code className="font-mono text-xs">falcosidekick.config</code> in Falco&apos;s values. A source with one cluster does not need the <b>cluster</b> field.</>,
            <>Repeats of one rule about one workload are one alert. Emergency, Alert and Critical show as critical, Error as high, Warning as medium and Notice as low. Lower priorities are dropped.</>,
          ]}
        />
      )}
      {open && (
        <p className="text-[13px] text-warning">This address is not encrypted, so the secret can be read on the network. Give KubeiQ a domain to serve it over HTTPS.</p>
      )}
      <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[13px] text-subtle">
        <span>
          {secret ? "Keep it out of files you commit or share. It only delivers alerts to this source." : <>Replace &lt;secret&gt; with the one you saved. It ends in <code className="font-mono">{source.hint.slice(-4)}</code>.</>}
        </span>
        <button
          type="button"
          className="font-medium text-accent hover:underline disabled:opacity-50"
          disabled={replace.isPending}
          onClick={async () => {
            const text = `${SENDERS[source.kind]} cannot deliver alerts until you give it the new one.`;
            if (await confirm({ title: `Replace the secret of ${source.name}?`, text, action: "Replace" })) replace.mutate();
          }}
        >
          Replace Secret
        </button>
      </p>
    </div>
  );
}

function Steps({ steps }: { steps: ReactNode[] }) {
  return (
    <div className="flex flex-col gap-3 text-sm text-muted [&_b]:font-medium [&_b]:text-fg">
      {steps.map((step, i) => (
        <div key={i}>{step}</div>
      ))}
    </div>
  );
}

/* ---------- Add and edit ---------- */

type ScopeDraft = { cluster_id: string; namespaces: string };
const NO_RULE: AlertRule = { label: "", value: "", cluster_id: null, namespace: null, workload: null };

function SourceForm({ source, onDone }: { source?: AlertSource; onDone: (saved?: AlertSource) => void }) {
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const nameOf = useClusterName();
  const [kind, setKind] = useState<AlertSender>(source?.kind ?? "alertmanager");
  const [name, setName] = useState(source?.name ?? "");
  const [scopes, setScopes] = useState<ScopeDraft[]>(
    source?.scopes.map((s) => ({ cluster_id: s.cluster_id, namespaces: s.namespaces.join(", ") })) ?? [{ cluster_id: "", namespaces: "" }],
  );
  const [useModel, setUseModel] = useState(source?.use_model ?? false);
  const [signing, setSigning] = useState("");
  const [labels, setLabels] = useState(source && { cluster: source.mapping.cluster.join(", "), namespace: source.mapping.namespace.join(", "), workload: source.mapping.workload.join(", ") });
  const [rules, setRules] = useState<AlertRule[]>(source?.mapping.rules ?? []);

  const chosen = scopes.filter((s) => s.cluster_id);
  // The product that shows what the model says. Without it the model is never asked.
  const answers = useProducts().has(kind === "falco" ? "security" : "doctor");
  const save = useMutation({
    mutationFn: () => {
      const mapping: AlertMapping | undefined = labels && {
        cluster: list(labels.cluster),
        namespace: list(labels.namespace),
        workload: list(labels.workload),
        rules: rules.filter((r) => r.label.trim() || r.value.trim()),
      };
      const body: AlertSourceInput = {
        name: name.trim(),
        kind,
        scopes: chosen.map((s) => ({ cluster_id: s.cluster_id, namespaces: list(s.namespaces) })),
        mapping,
        use_model: useModel,
        enabled: source?.enabled ?? true,
        signing_secret: signing.trim() || undefined,
      };
      return source ? api.saveAlertSource(source.id, body) : api.createAlertSource(body);
    },
    onSuccess: (saved) => onDone(saved),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const setScope = (index: number, patch: Partial<ScopeDraft>) => setScopes(scopes.map((s, i) => (i === index ? { ...s, ...patch } : s)));
  const setRule = (index: number, patch: Partial<AlertRule>) => setRules(rules.map((r, i) => (i === index ? { ...r, ...patch } : r)));
  // A cluster that left its project may stay on the source until someone removes it.
  const options = [...new Set([...(clusters.data ?? []).map((c) => c.id), ...chosen.map((s) => s.cluster_id)])];
  const free = options.filter((id) => !scopes.some((s) => s.cluster_id === id));

  return (
    <form onSubmit={submit} className={`flex flex-col gap-5 ${source ? "border-t border-border pt-4" : "rounded-lg border border-border bg-bg p-4"}`}>
      {!source && (
        <div role="radiogroup" aria-label="Tool" className="flex flex-wrap gap-2">
          {(Object.keys(SENDERS) as AlertSender[]).map((id) => (
            <Choice key={id} selected={kind === id} onSelect={() => setKind(id)}>
              {SENDERS[id]}
              {NEW_SENDERS.includes(id) && <Preview className="ml-1.5" />}
            </Choice>
          ))}
        </div>
      )}
      <Field label="Name" hint="Shown next to its alerts">
        <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder={`Production ${SENDERS[kind]}`} maxLength={60} pattern="[A-Za-z0-9][A-Za-z0-9 ._\-]*" title="Letters, digits, spaces, dots, dashes and underscores" required />
      </Field>
      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium">Clusters and Namespaces</span>
        <p className="text-[13px] text-subtle">{kind === "falco" ? "Alerts about anything else are kept on this page only. For alerts about the nodes themselves, leave the namespaces empty" : "Alerts about anything else are kept on this page and start nothing"}</p>
        {scopes.map((scope, index) => (
          <div key={index} className="grid items-center gap-2 sm:grid-cols-[1fr_1fr_auto]">
            <select className={input} value={scope.cluster_id} onChange={(e) => setScope(index, { cluster_id: e.target.value })} aria-label="Cluster" required>
              <option value="">Choose a cluster</option>
              {options.filter((id) => id === scope.cluster_id || free.includes(id)).map((id) => (
                <option key={id} value={id}>
                  {nameOf(id)}
                </option>
              ))}
            </select>
            <input className={input} value={scope.namespaces} onChange={(e) => setScope(index, { namespaces: e.target.value })} placeholder="All namespaces, or e.g. shop, payments" aria-label="Namespaces" />
            {scopes.length > 1 && (
              <button type="button" className={`px-2 ${dangerAction}`} onClick={() => setScopes(scopes.filter((_, i) => i !== index))}>
                Remove
              </button>
            )}
          </div>
        ))}
        {free.length > 0 && chosen.length === scopes.length && (
          <div>
            <button type="button" className="text-sm text-accent hover:underline" onClick={() => setScopes([...scopes, { cluster_id: "", namespaces: "" }])}>
              Add Cluster
            </button>
          </div>
        )}
      </div>
      {source && SIGNING[source.kind] && (
        <Field label="Signing secret" hint={source.signed ? "Configured. Type a new value to replace it" : SIGNING[source.kind]}>
          <input className={`${input} font-mono text-[13px]`} type="password" autoComplete="off" value={signing} onChange={(e) => setSigning(e.target.value)} placeholder={source.signed ? "Configured" : ""} maxLength={256} />
        </Field>
      )}
      {answers && (
        <div className="flex flex-col gap-1.5">
          <Switch checked={useModel} onChange={setUseModel} label={kind === "falco" ? "Let the AI model say what each alert may mean" : "Let the AI model look at what the rules cannot explain"} />
          <p className="pl-12 text-[13px] text-subtle">
            {kind === "falco" && "The model gets the command lines Falco reports, with known secrets masked. "}Off by default: alerts arrive with nobody watching. When on, it stays within the daily token budget set under AI Model
          </p>
        </div>
      )}
      {labels && (
        <div className="flex flex-col gap-4 border-t border-border pt-4">
          <div className="flex flex-col gap-1">
            <span className="text-sm font-medium">How Alerts Are Matched</span>
            <p className="text-[13px] text-subtle">The labels that name each part, separated by commas. The first one an alert carries is used</p>
          </div>
          {(
            [
              ["cluster", "Cluster", "Its value must be the cluster's name in KubeiQ. Without one, a source with a single cluster uses that"],
              ["namespace", "Namespace", undefined],
              ["workload", "Workload", undefined],
            ] as const
          ).map(([id, label, hint]) => (
            <Field key={id} label={label} hint={hint}>
              <input className={`${input} font-mono text-[13px]`} value={labels[id]} onChange={(e) => setLabels({ ...labels, [id]: e.target.value })} required />
            </Field>
          ))}
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <span className="text-sm font-medium">Rules</span>
              <p className="text-[13px] text-subtle">For values that are not names in KubeiQ: when a label has this value, the alert is about what you choose</p>
            </div>
            {rules.map((rule, index) => (
              <div key={index} className="flex flex-col gap-2 rounded-lg border border-border p-3">
                <div className="grid gap-2 sm:grid-cols-2">
                  <input className={input} value={rule.label} onChange={(e) => setRule(index, { label: e.target.value })} placeholder="Label, e.g. service" aria-label="Label" required />
                  <input className={input} value={rule.value} onChange={(e) => setRule(index, { value: e.target.value })} placeholder="Value, e.g. Payments API" aria-label="Value" required />
                </div>
                <div className="grid gap-2 sm:grid-cols-3">
                  <select className={input} value={rule.cluster_id ?? ""} onChange={(e) => setRule(index, { cluster_id: e.target.value || null })} aria-label="The alert's cluster">
                    <option value="">Cluster from labels</option>
                    {chosen.map((s) => (
                      <option key={s.cluster_id} value={s.cluster_id}>
                        {nameOf(s.cluster_id)}
                      </option>
                    ))}
                  </select>
                  <input className={input} value={rule.namespace ?? ""} onChange={(e) => setRule(index, { namespace: e.target.value || null })} placeholder="Namespace" aria-label="The alert's namespace" />
                  <input className={input} value={rule.workload ?? ""} onChange={(e) => setRule(index, { workload: e.target.value || null })} placeholder="Workload" aria-label="The alert's workload" />
                </div>
                <button type="button" className={`self-start ${dangerAction}`} onClick={() => setRules(rules.filter((_, i) => i !== index))}>
                  Remove Rule
                </button>
              </div>
            ))}
            <div>
              <button type="button" className="text-sm text-accent hover:underline" onClick={() => setRules([...rules, NO_RULE])}>
                Add Rule
              </button>
            </div>
          </div>
        </div>
      )}
      {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Saving" : source ? "Save" : "Add Source"}
        </button>
        <button type="button" className={secondaryButton} onClick={() => onDone()}>
          Cancel
        </button>
      </div>
    </form>
  );
}
