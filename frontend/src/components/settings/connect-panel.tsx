"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";

import { Step } from "@/components/settings/cluster-parts";
import { Field, input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Skeleton } from "@/components/states";
import { Dot, Spinner, Terminal } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, apiOrigin, type ConnectStatus } from "@/lib/api";

type Place = {
  id: "gke" | "eks" | "aks" | "minikube" | "kind" | "other";
  label: string;
  /** Gives kubectl access. Each `<value>` in it is a field the user fills in. */
  login?: string;
  /** Clusters on this machine: the name they get by default, and the kubectl context that makes. */
  local?: { name: string; list: string; context: (name: string) => string };
  hint?: string;
};

/** Where the cluster runs: clouds first give kubectl access the usual way. */
const WHERE: Place[] = [
  {
    id: "gke",
    label: "GKE",
    login: "gcloud container clusters get-credentials <cluster> --location <location> --project <project>",
  },
  { id: "eks", label: "EKS", login: "aws eks update-kubeconfig --name <cluster> --region <region>" },
  {
    id: "aks",
    label: "AKS",
    login: "az aks get-credentials --resource-group <resource-group> --name <cluster>",
  },
  {
    id: "minikube",
    label: "minikube",
    local: { name: "minikube", list: "minikube profile list", context: (name) => name },
    hint: "Run it on the machine where minikube runs. If KubeiQ runs there too, the command links the two",
  },
  {
    id: "kind",
    label: "kind",
    local: { name: "kind", list: "kind get clusters", context: (name) => `kind-${name}` },
    hint: "Run it on the machine where kind runs",
  },
  { id: "other", label: "Other" },
];

/** The fields of the login commands. */
const LOGIN_FIELDS: Record<string, { label: string; example: string }> = {
  cluster: { label: "Cluster name", example: "production" },
  location: { label: "Region or zone", example: "europe-west1" },
  project: { label: "Google Cloud project ID", example: "my-project" },
  region: { label: "AWS region", example: "eu-west-1" },
  "resource-group": { label: "Resource group", example: "my-group" },
};
const loginFields = (login: string) => [...login.matchAll(/<([a-z-]+)>/g)].map((m) => m[1]);

/** A kubectl context or cluster name, as typed: no spaces or shell characters. */
const cleanContext = (value: string) => value.trim().replace(/[^A-Za-z0-9_.:@/-]/g, "");
const cleanName = (value: string) =>
  value.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);

/**
 * A one-time code (it works once, for 15 minutes) and its live state, polled until the cluster
 * is connected. Everything that shows clusters is refreshed when it is.
 */
function useConnectCode(project: string | null, replaces?: string, enabled = true) {
  const queryClient = useQueryClient();
  const code = useQuery({
    queryKey: ["connect-code", project, replaces ?? null],
    queryFn: () => api.createConnectCode(project, replaces),
    enabled,
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const status = useQuery({
    queryKey: ["connect-status", code.data?.id],
    queryFn: () => api.connectStatus(code.data!.id),
    enabled: Boolean(code.data),
    refetchInterval: (query) => {
      const state = query.state.data?.state;
      return state === "connected" || state === "expired" ? false : 2000;
    },
  });
  const connected = status.data?.state === "connected" ? status.data : null;
  useEffect(() => {
    if (!connected) return;
    for (const key of [["clusters"], ["settings", "kubeconfigs"], ["projects"], ["plan"]])
      queryClient.invalidateQueries({ queryKey: key });
  }, [connected, queryClient]);
  return { code, status, connected };
}

/** A short name for a context: gke_<project>_<location>_<name> and EKS ARNs end in the name. */
export function shortName(context: string): string {
  const name = context.startsWith("gke_") ? context.split("_").at(-1) : context.split("/").at(-1);
  return cleanName(name || context) || "cluster";
}

/**
 * Fix a cluster KubeiQ cannot use, such as a context that logs in through gcloud: one command
 * gives KubeiQ its own read-only access, and the new cluster takes the old one's place.
 */
export function FixPanel({ clusterId, context, onDone }: { clusterId: string; context: string; onDone: () => void }) {
  const { code, status } = useConnectCode(null, clusterId);
  const command = code.data && `curl -fsSL ${apiOrigin()}/api/v1/connect.sh | sh -s -- --code ${
    code.data.code
  } --context ${cleanContext(context)} --name ${shortName(context)}`;
  return (
    <div className="flex flex-col gap-3 rounded-lg bg-surface p-3">
      {code.error ? (
        <p className="text-sm text-danger">{(code.error as Error).message}</p>
      ) : (
        <Command text={command} />
      )}
      <p className="text-[13px] text-subtle">
        Run it where you are signed in and kubectl reaches this cluster (for this server&apos;s own
        kubeconfig, that is this server). Your login is used once, to create KubeiQ&apos;s read-only
        access (no Secrets). The new cluster then takes this one&apos;s place
      </p>
      <Progress status={status.data} onRenew={() => code.refetch()} onDone={onDone} />
    </div>
  );
}

/**
 * Connect a cluster with one command: it carries a one-time code, creates KubeiQ's read-only
 * access and hands it to KubeiQ, and this panel shows the cluster the moment it is connected.
 */
export function ConnectPanel({
  onConnected,
  onClose,
}: {
  onConnected: (kubeconfig?: string) => void;
  onClose: () => void;
}) {
  const [where, setWhere] = useState<Place["id"]>("gke");
  const [options, setOptions] = useState(false);
  const [name, setName] = useState("");
  const [context, setContext] = useState("");
  const [localNames, setLocalNames] = useState<Record<string, string>>({});
  const [login, setLogin] = useState<Record<string, string>>({});
  const [changes, setChanges] = useState(false);
  const [paste, setPaste] = useState(false);
  const hosted = useMe().data?.hosted;
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const [projectId, setProjectId] = useState<string | null>(null);
  const project = projectId ?? projects.data?.[0]?.id ?? null;
  // A cluster on someone's own machine has no address KubeiQ Cloud could call.
  const places = hosted ? WHERE.filter((w) => w.id !== "minikube" && w.id !== "kind") : WHERE;
  const chosen = places.find((w) => w.id === where) ?? places[0];

  const { code, status, connected } = useConnectCode(project, undefined, projects.isFetched);

  const { local } = chosen;
  const ctx = local ? local.context(cleanContext(localNames[chosen.id] ?? "") || local.name) : cleanContext(context);
  const args = [
    `--code ${code.data?.code}`,
    ...(cleanName(name) ? [`--name ${cleanName(name)}`] : []),
    ...(ctx ? [`--context ${ctx}`] : []),
    ...(changes ? ["--changes"] : []),
  ].join(" ");
  const command = code.data && `curl -fsSL ${apiOrigin()}/api/v1/connect.sh | sh -s -- ${args}`;

  if (paste) return <PasteKubeconfig onAdded={onConnected} onBack={() => setPaste(false)} />;

  return (
    <div className="flex flex-col gap-6 rounded-lg border border-border bg-bg p-4">
      <Step n={1} title="Where Does It Run?">
        <div role="tablist" aria-label="Where the cluster runs" className="flex flex-wrap gap-1.5">
          {places.map((w) => (
            <button
              key={w.id}
              type="button"
              role="tab"
              aria-selected={w.id === where}
              onClick={() => setWhere(w.id)}
              className={`h-8 rounded-lg px-3 text-sm transition-colors ${
                w.id === where ? "bg-surface-2 font-medium text-fg" : "text-muted hover:text-fg"
              }`}
            >
              {w.label}
            </button>
          ))}
        </div>
        {chosen.login && (
          <>
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {loginFields(chosen.login).map((id) => (
                <Field key={id} label={LOGIN_FIELDS[id].label}>
                  <input
                    className={input}
                    value={login[id] ?? ""}
                    onChange={(e) => setLogin({ ...login, [id]: e.target.value })}
                    placeholder={LOGIN_FIELDS[id].example}
                    spellCheck={false}
                    autoCapitalize="off"
                    maxLength={120}
                  />
                </Field>
              ))}
            </div>
            <Terminal
              commands={[chosen.login.replace(/<([a-z-]+)>/g, (value, id) => cleanContext(login[id] ?? "") || value)]}
            />
            <p className="text-[13px] text-subtle">
              This gives kubectl access to the cluster. Skip it if <Code>kubectl get nodes</Code> already works
            </p>
          </>
        )}
        {local && (
          <div className="sm:max-w-sm">
            <Field
              label="Cluster name"
              hint={
                <>
                  <Code>{local.name}</Code> is the default. Run <Code>{local.list}</Code> to see yours
                </>
              }
            >
              <input
                className={input}
                value={localNames[chosen.id] ?? local.name}
                onChange={(e) => setLocalNames({ ...localNames, [chosen.id]: e.target.value })}
                placeholder={local.name}
                spellCheck={false}
                autoCapitalize="off"
                maxLength={120}
              />
            </Field>
          </div>
        )}
      </Step>

      <Step n={2} title="Run This Command">
        {code.error ? (
          <p className="text-sm text-danger">{(code.error as Error).message}</p>
        ) : (
          <Command text={command} />
        )}
        <p className="text-[13px] text-subtle">
          {chosen.hint ??
            (hosted
              ? "Run it anywhere kubectl reaches the cluster: your laptop or Cloud Shell"
              : "Run it anywhere kubectl reaches the cluster: your laptop, Cloud Shell or this server")}
          . It gives KubeiQ read-only access (no Secrets) and connects the cluster
          {code.data?.project ? ` to project ${code.data.project}` : ""}.
        </p>

        <button
          type="button"
          onClick={() => setOptions(!options)}
          aria-expanded={options}
          className="self-start text-sm font-medium text-accent hover:underline"
        >
          {options ? "Hide options" : "Options"}
        </button>
        {options && (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Name in KubeiQ" hint="Defaults to the kubectl context">
              <input
                className={input}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={ctx || "production"}
                maxLength={40}
              />
            </Field>
            {!local && (
              <Field
                label="kubectl context"
                hint={
                  <>
                    Defaults to the current one. List them with <Code>kubectl config get-contexts</Code>
                  </>
                }
              >
                <input
                  className={`${input} font-mono placeholder:font-sans`}
                  value={context}
                  onChange={(e) => setContext(e.target.value)}
                  placeholder="current context"
                  spellCheck={false}
                  autoCapitalize="off"
                  maxLength={120}
                />
              </Field>
            )}
            {(projects.data?.length ?? 0) > 1 && (
              <Field label="Project">
                <select
                  className={input}
                  value={project ?? ""}
                  onChange={(e) => setProjectId(e.target.value)}
                >
                  {projects.data?.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            <label className="flex items-start gap-2 text-sm text-muted sm:col-span-2">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={changes}
                onChange={(e) => setChanges(e.target.checked)}
              />
              Also allow the changes KubeiQ offers (scale, restart), when an admin turns them on
            </label>
          </div>
        )}
      </Step>

      <Step n={3} title="Connected">
        <Progress
          status={status.data}
          onRenew={() => code.refetch()}
          onDone={() => {
            onConnected(connected?.cluster ?? undefined);
            onClose();
          }}
        />
      </Step>

      {hosted ? (
        <p className="text-[13px] text-subtle">
          This works when the cluster&apos;s API server has a public address. For a private cluster, use the Agent.
        </p>
      ) : (
        <p className="text-[13px] text-subtle">
          Is this machine unable to reach KubeiQ?{" "}
          <button type="button" onClick={() => setPaste(true)} className="font-medium text-accent hover:underline">
            Add a kubeconfig file instead
          </button>
        </p>
      )}
    </div>
  );
}

/** The command to run, or its place while the one-time code is on its way: never a placeholder. */
function Command({ text }: { text: string | undefined }) {
  if (text) return <Terminal commands={[text]} />;
  return (
    <div role="status" aria-label="Preparing the command">
      <Skeleton className="h-16 w-full" />
    </div>
  );
}

function Progress({
  status,
  onRenew,
  onDone,
}: {
  status: ConnectStatus | undefined;
  onRenew: () => void;
  onDone: () => void;
}) {
  if (!status) return null;
  if (status.state === "connected")
    return (
      <div className="flex flex-col gap-3">
        <p className="flex flex-wrap items-center gap-2 text-sm" aria-live="polite">
          <Dot tone="healthy" />
          <span className="font-medium">{status.cluster} is connected</span>
          {status.version && <span className="text-subtle">Kubernetes {status.version}</span>}
        </p>
        {status.note && <p className="text-[13px] text-warning">{status.note}</p>}
        <button type="button" className={`${primaryButton} self-start`} onClick={onDone}>
          Done
        </button>
      </div>
    );
  if (status.state === "expired")
    return (
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span className="text-muted">This command expired</span>
        <button type="button" className={secondaryButton} onClick={onRenew}>
          Get a New Command
        </button>
      </div>
    );
  return (
    <div className="flex flex-col gap-2" aria-live="polite">
      <p className="flex items-center gap-2.5 text-sm text-muted">
        <Spinner />
        {status.state === "failed"
          ? "Waiting for the command to run again"
          : "Waiting for the command to run"}
      </p>
      {status.error && (
        <p className="break-words rounded-lg bg-warning-soft px-3 py-2 text-[13px] text-fg">
          {status.error}
        </p>
      )}
    </div>
  );
}

/** For machines that cannot reach KubeiQ: create the file with connect.sh, then paste it here. */
export function PasteKubeconfig({
  onAdded,
  onBack,
}: {
  onAdded: (kubeconfig?: string) => void;
  onBack: () => void;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [content, setContent] = useState("");
  const toast = useToast();
  const add = useMutation({
    mutationFn: () => api.addKubeconfig(cleanName(name), content),
    onSuccess: (file) => {
      queryClient.invalidateQueries({ queryKey: ["clusters"] });
      queryClient.invalidateQueries({ queryKey: ["settings", "kubeconfigs"] });
      toast(`Added ${file.name}`);
      onAdded(file.name);
      onBack();
    },
  });
  const readFile = async (file: File | undefined) => {
    if (!file) return;
    setContent(await file.text());
    if (!name) setName(cleanName(file.name.replace(/\.(ya?ml|conf|config)$/i, "")));
  };
  const create = `curl -fsSL ${apiOrigin()}/api/v1/connect.sh | sh -s -- > kubeiq-cluster.yaml`;

  return (
    <div className="flex flex-col gap-6 rounded-lg border border-border bg-bg p-4">
      <Step n={1} title="Create the File">
        <Terminal commands={[create]} />
        <p className="text-[13px] text-subtle">
          Run it where kubectl reaches the cluster, then copy <Code>kubeiq-cluster.yaml</Code> here.
          A kubeconfig you already have works too, unless it logs in through gcloud, aws or az
        </p>
      </Step>
      <Step n={2} title="Add It">
        <Field label="Name" hint="How it appears in KubeiQ. Lowercase letters, numbers and dashes">
          <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="production" maxLength={40} />
        </Field>
        <Field label="Kubeconfig" hint="Paste the file or choose it from your computer">
          <textarea
            className={`${input} h-40 py-2 font-mono text-xs`}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder={"apiVersion: v1\nkind: Config\n..."}
            spellCheck={false}
          />
        </Field>
        <input
          type="file"
          accept=".yaml,.yml,.conf,.config,text/yaml"
          onChange={(e) => readFile(e.target.files?.[0])}
          className="text-sm text-muted file:mr-3 file:rounded-md file:border file:border-border file:bg-surface file:px-3 file:py-1.5 file:text-sm file:text-fg"
        />
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            className={primaryButton}
            disabled={add.isPending || !cleanName(name) || !content.trim()}
            onClick={() => add.mutate()}
          >
            {add.isPending ? "Adding" : "Add Cluster"}
          </button>
          <button type="button" className={secondaryButton} onClick={onBack}>
            Back
          </button>
          {add.error && <span className="text-sm text-danger">{(add.error as Error).message}</span>}
        </div>
      </Step>
    </div>
  );
}

function Code({ children }: { children: ReactNode }) {
  return (
    <code className="whitespace-nowrap font-mono text-xs text-muted [font-variant-ligatures:none]">
      {children}
    </code>
  );
}
