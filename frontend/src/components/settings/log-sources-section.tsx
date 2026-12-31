"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { Choice, dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Spinner, TimeAgo } from "@/components/ui";
import { api, type Cluster } from "@/lib/api";
import {
  DEFAULT_FIELDS,
  DEFAULT_INDEX,
  KIND_NAMES,
  logSources,
  type LogSource,
  type LogSourceAuth,
  type LogSourceFields,
  type LogSourceInput,
  type LogSourceKind,
  type LogSourceTest,
} from "@/lib/log-sources";

const KEY = ["settings", "log-sources"];
const KINDS: LogSourceKind[] = ["loki", "elasticsearch", "opensearch"];
const SIGN_IN: [LogSourceAuth, string][] = [
  ["none", "None"],
  ["basic", "Username and password"],
  ["bearer", "Token"],
];
const PLACEHOLDER: Record<LogSourceKind, string> = {
  loki: "http://loki.internal:3100",
  elasticsearch: "https://elasticsearch.internal:9200",
  opensearch: "https://opensearch.internal:9200",
};

/** Settings › Log Sources: where earlier logs are read from (ADR 0056). */
export function LogSourcesSection() {
  const sources = useQuery({ queryKey: KEY, queryFn: logSources.list });
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  // The source in the form: one being edited, "new" for an empty form, or none.
  const [editing, setEditing] = useState<LogSource | "new" | null>(null);
  const list = sources.data ?? [];
  const open = editing ?? (sources.data && list.length === 0 ? "new" : null);
  return (
    <Section
      id="logs"
      title="Log Sources"
      preview="with a production Loki, or any Elasticsearch or OpenSearch"
      description="Kubernetes keeps one earlier run of a container, and nothing of a pod that is gone. Connect Loki, Elasticsearch or OpenSearch and KubeiQ reads the earlier lines from there"
    >
      <div className="flex flex-col gap-6">
        <QueryState query={sources} rows={2} title="The log sources did not load" />
        {list.length > 0 && (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {list.map((source) => (
              <Row
                key={source.id}
                source={source}
                clusters={clusters.data ?? []}
                onEdit={() => setEditing(source)}
                onRemoved={() => setEditing((e) => (e !== "new" && e?.id === source.id ? null : e))}
              />
            ))}
          </ul>
        )}
        {sources.data && open === null && (
          <div>
            <button type="button" className={secondaryButton} onClick={() => setEditing("new")}>
              Add Log Source
            </button>
          </div>
        )}
        {sources.data && open !== null && (
          <SourceForm
            key={open === "new" ? "new" : open.id}
            source={open === "new" ? null : open}
            clusters={clusters.data ?? []}
            canCancel={list.length > 0}
            onDone={() => setEditing(null)}
          />
        )}
      </div>
    </Section>
  );
}

function covers(source: LogSource, clusters: Cluster[]) {
  if (source.clusters.length === 0) return "Every cluster";
  const names = source.clusters.map((id) => clusters.find((c) => c.id === id)?.name ?? id);
  return names.length <= 2 ? names.join(", ") : `${names.length} clusters`;
}

function TestLine({ result }: { result: LogSourceTest }) {
  return (
    <div role="status" className="flex flex-col gap-1 text-sm">
      <p className={result.ok ? "text-healthy" : "text-danger"}>{result.message}</p>
      {result.warning && <p className="text-warning">{result.warning}</p>}
      {result.detail && <p className="break-words font-mono text-xs text-muted">{result.detail}</p>}
    </div>
  );
}

function Row({ source, clusters, onEdit, onRemoved }: { source: LogSource; clusters: Cluster[]; onEdit: () => void; onRemoved: () => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const test = useMutation({ mutationFn: () => logSources.test(source.id) });
  const remove = useMutation({
    mutationFn: () => logSources.remove(source.id),
    onSuccess: () => {
      onRemoved();
      toast("Log source removed");
    },
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  return (
    <li className="flex flex-col gap-2 px-4 py-3">
      <div className="flex items-center gap-4">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium">{source.name}</p>
          <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
            <span>{KIND_NAMES[source.kind]}</span>
            <span className="truncate font-mono text-xs leading-5">{source.url}</span>
            <span>{covers(source, clusters)}</span>
            <span>
              Saved <TimeAgo value={source.updated_at} />
            </span>
          </p>
        </div>
        {test.isPending && <Spinner />}
        <button type="button" className={textAction} aria-label={`Test ${source.name}`} disabled={test.isPending} onClick={() => test.mutate()}>
          Test
        </button>
        <button type="button" className={textAction} aria-label={`Edit ${source.name}`} onClick={onEdit}>
          Edit
        </button>
        <button
          type="button"
          className={dangerAction}
          aria-label={`Remove ${source.name}`}
          disabled={remove.isPending}
          onClick={async () => {
            if (await confirm({ title: `Remove ${source.name}?`, text: "Diagnoses and the log view go back to what the nodes still have", action: "Remove" })) remove.mutate();
          }}
        >
          Remove
        </button>
      </div>
      {source.problem && !test.data && (
        <p role="alert" className="text-sm text-warning">
          {source.problem}
        </p>
      )}
      {test.data && <TestLine result={test.data} />}
      {test.error && (
        <p role="alert" className="text-sm text-danger">
          {test.error.message}
        </p>
      )}
    </li>
  );
}

function SourceForm({ source, clusters, canCancel, onDone }: { source: LogSource | null; clusters: Cluster[]; canCancel: boolean; onDone: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [kind, setKind] = useState<LogSourceKind>(source?.kind ?? "loki");
  const [name, setName] = useState(source?.name ?? "");
  const [url, setUrl] = useState(source?.url ?? "");
  const [auth, setAuth] = useState<LogSourceAuth>(source?.auth ?? "none");
  const [username, setUsername] = useState(source?.username ?? "");
  const [secret, setSecret] = useState("");
  const [tenant, setTenant] = useState(source?.tenant ?? "");
  const [index, setIndex] = useState(source?.index ?? DEFAULT_INDEX);
  const [chosen, setChosen] = useState<string[]>(source?.clusters ?? []);
  const [every, setEvery] = useState((source?.clusters.length ?? 0) === 0);
  const [fields, setFields] = useState<LogSourceFields>(source?.fields ?? DEFAULT_FIELDS[source?.kind ?? "loki"]);
  const [clusterField, setClusterField] = useState(source?.cluster_field ?? "");
  const [clusterValues, setClusterValues] = useState<Record<string, string>>(source?.cluster_values ?? {});
  const [caCert, setCaCert] = useState(source?.ca_cert ?? "");
  const form = useRef<HTMLFormElement>(null);
  const documents = kind !== "loki";
  // More than one cluster in one store: every read is narrowed to the cluster asked about.
  const several = every || chosen.length !== 1;
  const labelled = every ? clusters : clusters.filter((c) => chosen.includes(c.id));
  const labelName = documents ? "Cluster field" : "Cluster label";
  // The saved secret is kept only for the same address and the same way to sign in.
  const keeps = Boolean(source?.secret_set) && source?.auth === auth && source?.url === url.trim().replace(/\/+$/, "");

  const body = (): LogSourceInput => ({
    name,
    kind,
    url,
    auth,
    username: auth === "basic" ? username : undefined,
    secret: auth !== "none" && secret ? secret : undefined,
    tenant: !documents && tenant ? tenant : undefined,
    index: documents ? index : undefined,
    clusters: every ? [] : chosen,
    fields,
    cluster_field: clusterField.trim() || undefined,
    cluster_values: clusterField.trim()
      ? Object.fromEntries(Object.entries(clusterValues).filter(([id, value]) => value.trim() && (every || chosen.includes(id))))
      : undefined,
    ca_cert: caCert || undefined,
  });
  const test = useMutation({ mutationFn: () => logSources.testForm(body(), source?.id) });
  const save = useMutation({
    mutationFn: () => logSources.save(body(), source?.id),
    onSuccess: (saved) => {
      toast(`Saved ${saved.name}`);
      queryClient.invalidateQueries({ queryKey: KEY });
      queryClient.invalidateQueries({ queryKey: ["logs", "coverage"] });
      onDone();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const pickKind = (next: LogSourceKind) => {
    // The usual names follow the kind, unless they were changed by hand.
    if (JSON.stringify(fields) === JSON.stringify(DEFAULT_FIELDS[kind])) setFields(DEFAULT_FIELDS[next]);
    setKind(next);
    test.reset();
  };
  const field = (key: keyof LogSourceFields, label: string) => (
    <Field label={label}>
      <input className={`${input} font-mono`} value={fields[key]} onChange={(e) => setFields({ ...fields, [key]: e.target.value })} required spellCheck={false} maxLength={255} />
    </Field>
  );

  return (
    <form ref={form} onSubmit={submit} className="flex flex-col gap-5" autoComplete="off">
      <h2 className="font-semibold">{source ? `Edit ${source.name}` : "Add a Log Source"}</h2>
      {source?.problem && (
        <p role="alert" className="text-sm text-warning">
          {source.problem}
        </p>
      )}
      <div role="radiogroup" aria-label="Kind" className="flex flex-wrap gap-2">
        {KINDS.map((k) => (
          <Choice key={k} selected={kind === k} onSelect={() => pickKind(k)}>
            {KIND_NAMES[k]}
          </Choice>
        ))}
      </div>
      <div className="grid items-start gap-5 sm:grid-cols-2">
        <Field label="Name">
          <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="Production logs" required maxLength={80} />
        </Field>
        <Field label="Address" hint="An address inside your network is fine. KubeiQ only reads">
          <input className={`${input} font-mono`} value={url} onChange={(e) => setUrl(e.target.value)} placeholder={PLACEHOLDER[kind]} required spellCheck={false} maxLength={2000} />
        </Field>
        {documents ? (
          <Field label="Index" hint="An index or a pattern. Several are separated by commas">
            <input className={`${input} font-mono`} value={index} onChange={(e) => setIndex(e.target.value)} placeholder={DEFAULT_INDEX} required spellCheck={false} />
          </Field>
        ) : (
          <Field label="Tenant ID" hint="Only for a Loki with tenants. Sent as X-Scope-OrgID">
            <input className={`${input} font-mono`} value={tenant} onChange={(e) => setTenant(e.target.value)} spellCheck={false} maxLength={150} />
          </Field>
        )}
      </div>

      <div className="flex flex-col gap-3">
        <p className="text-sm font-medium">Sign In</p>
        <div role="radiogroup" aria-label="Sign in" className="flex flex-wrap gap-2">
          {SIGN_IN.map(([id, label]) => (
            <Choice key={id} selected={auth === id} onSelect={() => setAuth(id)}>
              {label}
            </Choice>
          ))}
        </div>
        {auth !== "none" && (
          <div className="grid items-start gap-5 sm:grid-cols-2">
            {auth === "basic" && (
              <Field label="Username">
                <input className={input} value={username} onChange={(e) => setUsername(e.target.value)} required maxLength={255} autoComplete="off" spellCheck={false} />
              </Field>
            )}
            <Field
              label={auth === "basic" ? "Password" : "Token"}
              hint={keeps ? "Saved. Leave it empty to keep it" : "Use an account that can only read logs. It is stored encrypted and never shown again"}
            >
              <input type="password" className={input} value={secret} onChange={(e) => setSecret(e.target.value)} required={!keeps} autoComplete="new-password" />
            </Field>
          </div>
        )}
      </div>

      <div className="flex flex-col gap-3">
        <p className="text-sm font-medium">Clusters</p>
        <div role="radiogroup" aria-label="Clusters" className="flex flex-wrap gap-2">
          <Choice selected={every} onSelect={() => setEvery(true)}>
            Every cluster
          </Choice>
          <Choice selected={!every} onSelect={() => setEvery(false)}>
            Only some
          </Choice>
        </div>
        {!every && (
          <ul className="flex flex-col gap-2">
            {clusters.map((cluster) => (
              <li key={cluster.id}>
                <label className="flex items-center gap-2.5 text-sm">
                  <input
                    type="checkbox"
                    className="h-4 w-4 shrink-0 accent-[var(--accent)]"
                    checked={chosen.includes(cluster.id)}
                    onChange={(e) => setChosen(e.target.checked ? [...chosen, cluster.id] : chosen.filter((id) => id !== cluster.id))}
                  />
                  <span className="font-mono text-[13px]">{cluster.name}</span>
                </label>
              </li>
            ))}
            {clusters.length === 0 && <li className="text-sm text-muted">No clusters are connected yet</li>}
          </ul>
        )}
        <div className="grid items-start gap-5 sm:grid-cols-2">
          <Field
            label={labelName}
            hint={
              several
                ? "Needed for more than one cluster. KubeiQ adds it to every read, so a cluster never shows another cluster's logs"
                : "Leave empty only when this store holds the logs of this cluster and no other. Without it, KubeiQ cannot tell another cluster's logs apart"
            }
          >
            <input
              className={`${input} font-mono`}
              value={clusterField}
              onChange={(e) => setClusterField(e.target.value)}
              placeholder={documents ? "kubernetes.cluster_name" : "cluster"}
              required={several}
              spellCheck={false}
              maxLength={255}
            />
          </Field>
        </div>
        {clusterField.trim() && labelled.length > 0 && (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-muted">
              The value of <span className="font-mono text-[13px]">{clusterField.trim()}</span> for each cluster. Left empty, the cluster&rsquo;s ID is used
            </p>
            <ul className="flex flex-col gap-2">
              {labelled.map((cluster) => (
                <li key={cluster.id} className="grid items-center gap-x-4 gap-y-1 sm:grid-cols-2">
                  <span className="truncate font-mono text-[13px]">{cluster.name}</span>
                  <input
                    className={`${input} font-mono`}
                    aria-label={`Value for ${cluster.name}`}
                    value={clusterValues[cluster.id] ?? ""}
                    onChange={(e) => setClusterValues({ ...clusterValues, [cluster.id]: e.target.value })}
                    placeholder={cluster.id}
                    spellCheck={false}
                    maxLength={512}
                  />
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <details className="group" open={Boolean(source?.ca_cert)}>
        <summary className="cursor-pointer text-sm font-medium text-muted hover:text-fg">{documents ? "Fields and More Options" : "Labels and More Options"}</summary>
        <div className="mt-4 flex flex-col gap-5">
          <p className="text-sm text-muted">
            {documents
              ? "The fields your log shipper writes. These are the ones Fluent Bit and Fluentd use"
              : "The labels your log shipper sets. These are the ones Promtail and Alloy use"}
          </p>
          <div className="grid items-start gap-5 sm:grid-cols-3">
            {field("namespace", "Namespace")}
            {field("pod", "Pod")}
            {field("container", "Container")}
            {documents && field("timestamp", "Time")}
            {documents && field("message", "Log line")}
          </div>
          <Field label="CA certificate" hint="Only for HTTPS with a private certificate authority. PEM form">
            <textarea className={`${input} h-28 resize-y py-2 font-mono !text-xs`} value={caCert} onChange={(e) => setCaCert(e.target.value)} placeholder="-----BEGIN CERTIFICATE-----" spellCheck={false} />
          </Field>
        </div>
      </details>

      {test.data && <TestLine result={test.data} />}
      {(save.error ?? test.error) && (
        <p role="alert" className="text-sm text-danger">
          {(save.error ?? test.error)?.message}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Saving" : source ? "Save Source" : "Add Source"}
        </button>
        <button type="button" className={secondaryButton} disabled={test.isPending}
          onClick={() => {
            // The same required fields as saving, shown by the browser on the field itself.
            if (form.current?.reportValidity()) test.mutate();
          }}
        >
          {test.isPending ? "Testing" : "Test"}
        </button>
        {(source || canCancel) && (
          <button type="button" className={secondaryButton} onClick={onDone}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
