"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, Switch, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { api, type Cluster } from "@/lib/api";
import { DEFAULT_TRUSTED, gitApi, PROVIDER_NAME, pullWord, type GitConnection, type GitProvider } from "@/lib/git";
import { upsert } from "@/lib/upsert";

const KEY = ["settings", "git"];
const TRUST_KEY = ["settings", "git", "trust"];
const CLUSTERS_KEY = ["clusters", "all"]; // shared with Settings, Projects

const words = (text: string) =>
  text
    .split(/[\s,]+/)
    .map((o) => o.trim())
    .filter(Boolean);

const TOKEN_HELP: Record<GitProvider, string> = {
  github: "A fine-grained token for only these repositories. Reading needs Contents and Pull requests: Read. Opening pull requests needs both as Read and write",
  gitlab: "A project or group access token. Reading needs read_api. Opening merge requests needs api and the Developer role",
};

/** Settings › Git: the hosts KubeiQ may read commits from, and open pull requests on. */
export function GitSection() {
  const connections = useQuery({ queryKey: KEY, queryFn: gitApi.connections });
  const clusters = useQuery({ queryKey: CLUSTERS_KEY, queryFn: api.allClusters });
  // Undefined while the clusters are being read: the form then says so, not "none".
  const known = clusters.data;
  // The connection in the form: one being edited, "new" for an empty form, or none.
  const [editing, setEditing] = useState<GitConnection | "new" | null>(null);
  const list = connections.data ?? [];
  const open = editing ?? (connections.data && list.length === 0 ? "new" : null);
  return (
    <Section
      id="git"
      title="Git"
      preview="with GitHub or GitLab themselves, only with a stand-in"
      description="Connect GitHub or GitLab, and an incident names the commit and pull request behind a change. If you allow it, KubeiQ opens a pull request with the fix. It never merges"
    >
      <div className="flex flex-col gap-6">
        <QueryState query={connections} rows={2} title="The Git connections did not load" />
        {list.length > 0 && (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {list.map((c) => (
              <Row key={c.id} connection={c} clusters={known ?? []} onEdit={() => setEditing(c)} onRemoved={() => setEditing((e) => (e !== "new" && e?.id === c.id ? null : e))} />
            ))}
          </ul>
        )}
        {connections.data && open === null && (
          <div>
            <button type="button" className={secondaryButton} onClick={() => setEditing("new")}>
              Add Connection
            </button>
          </div>
        )}
        {open !== null && (
          <ConnectionForm
            key={open === "new" ? "new" : open.id}
            connection={open === "new" ? null : open}
            clusters={known}
            canCancel={list.length > 0}
            onDone={() => setEditing(null)}
          />
        )}
        {connections.data && known && known.length > 0 && <TrustForm clusters={known} />}
      </div>
    </Section>
  );
}

function Row({ connection, clusters, onEdit, onRemoved }: { connection: GitConnection; clusters: Cluster[]; onEdit: () => void; onRemoved: () => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: () => gitApi.removeConnection(connection.id),
    onSuccess: () => {
      onRemoved();
      toast("Connection removed");
    },
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  const test = useMutation({
    mutationFn: () => gitApi.testConnection(connection.id),
    onSuccess: (result) => {
      if (result.ok) toast(result.message);
      else toast.error(result.message);
      queryClient.invalidateQueries({ queryKey: KEY });
    },
    onError: (error) => toast.error(error.message),
  });
  const scope = connection.all_repositories ? "All repositories the token can see" : `Only ${connection.owners.join(", ")}`;
  const names = connection.clusters.map((id) => clusters.find((c) => c.id === id)?.name ?? id);
  const unused = connection.clusters.length === 0;
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
      <div className="min-w-0 flex-1 basis-64">
        <p className="truncate text-sm font-medium">
          {connection.name}
          <span className="font-normal text-subtle">
            {" "}
            · {PROVIDER_NAME[connection.provider]}
            {connection.host !== "github.com" && connection.host !== "gitlab.com" ? ` on ${connection.host}` : ""}
          </span>
        </p>
        <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
          <span className="truncate">{scope}</span>
          <span>{connection.pull_requests ? `May open ${pullWord(connection.provider)}s` : "Reads only"}</span>
          {!unused && (
            <span className="truncate">
              For {names.join(", ")}
              {connection.namespaces.length > 0 ? `, namespaces ${connection.namespaces.join(", ")}` : ""}
            </span>
          )}
          <span>Token ends in {connection.token_hint}</span>
          {connection.login && <span>Signed in as {connection.login}</span>}
          <span>
            Saved <TimeAgo value={connection.updated_at} />
          </span>
        </p>
        {unused && (
          <p className="mt-1 text-[13px] text-warning">
            Not used yet. Choose the clusters that may use this connection:{" "}
            <button type="button" className="underline hover:text-fg" onClick={onEdit}>
              edit it
            </button>
          </p>
        )}
      </div>
      <button type="button" className={textAction} disabled={test.isPending} onClick={() => test.mutate()}>
        {test.isPending ? "Testing" : "Test"}
      </button>
      <button type="button" className={textAction} aria-label={`Edit ${connection.name}`} onClick={onEdit}>
        Edit
      </button>
      <button
        type="button"
        className={dangerAction}
        aria-label={`Remove ${connection.name}`}
        disabled={remove.isPending}
        onClick={async () => {
          if (await confirm({ title: `Remove ${connection.name}?`, text: "Incidents no longer name commits from its repositories, and no pull requests can be opened there", action: "Remove" }))
            remove.mutate();
        }}
      >
        Remove
      </button>
    </li>
  );
}

function ConnectionForm({
  connection,
  clusters: read,
  canCancel,
  onDone,
}: {
  connection: GitConnection | null;
  clusters: Cluster[] | undefined;
  canCancel: boolean;
  onDone: () => void;
}) {
  const clusters = read ?? [];
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState(connection?.name ?? "");
  const [provider, setProvider] = useState<GitProvider>(connection?.provider ?? "github");
  const publicHost = provider === "github" ? "github.com" : "gitlab.com";
  const [host, setHost] = useState(connection && connection.host !== "github.com" && connection.host !== "gitlab.com" ? connection.host : "");
  const [token, setToken] = useState("");
  const [owners, setOwners] = useState((connection?.owners ?? []).join(", "));
  const [all, setAll] = useState(connection?.all_repositories ?? false);
  const [chosen, setChosen] = useState<string[]>(connection?.clusters ?? []);
  const [namespaces, setNamespaces] = useState((connection?.namespaces ?? []).join(", "));
  const [pulls, setPulls] = useState(connection?.pull_requests ?? false);
  // A cluster that was removed since stays listed, so saving does not drop it unnoticed.
  const listed = [...clusters.map((c) => ({ id: c.id, name: c.name })), ...chosen.filter((id) => !clusters.some((c) => c.id === id)).map((id) => ({ id, name: id }))];
  const sameHost = connection !== null && connection.provider === provider && connection.host === (host.trim().toLowerCase() || publicHost);
  const body = () => ({
    name,
    provider,
    host,
    token: token || undefined,
    owners: all ? [] : words(owners),
    all_repositories: all,
    clusters: chosen,
    namespaces: words(namespaces),
    pull_requests: pulls && !all,
  });
  const save = useMutation({
    mutationFn: () => (connection ? gitApi.editConnection(connection.id, body()) : gitApi.addConnection(body())),
    onSuccess: (saved) => {
      toast(`Saved ${saved.name}`);
      // The saved one is in the list before the form closes.
      queryClient.setQueryData<GitConnection[]>(KEY, (now) => upsert(now, saved, (c) => c.id === saved.id));
      queryClient.invalidateQueries({ queryKey: KEY });
      onDone();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const word = pullWord(provider);
  return (
    <form onSubmit={submit} className="flex max-w-md flex-col gap-4" autoComplete="off">
      <h2 className="font-semibold">{connection ? `Edit ${connection.name}` : "Add a Connection"}</h2>
      <Field label="Name">
        <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="Deploy repositories" required maxLength={64} />
      </Field>
      <Field label="Host">
        <select className={input} value={provider} onChange={(e) => setProvider(e.target.value as GitProvider)}>
          <option value="github">GitHub</option>
          <option value="gitlab">GitLab</option>
        </select>
      </Field>
      <Field label="Your Own Server" hint={`Leave it empty for ${publicHost}. For GitHub Enterprise Server or your own GitLab, its host name`}>
        <input className={input} value={host} onChange={(e) => setHost(e.target.value)} placeholder={provider === "github" ? "github.example.com" : "gitlab.example.com"} spellCheck={false} />
      </Field>
      <Field label="Access Token" hint={sameHost ? "Saved. Leave it empty to keep it" : `${TOKEN_HELP[provider]}. It is stored encrypted and never shown again`}>
        <input type="password" className={input} value={token} onChange={(e) => setToken(e.target.value)} required={!sameHost} minLength={8} autoComplete="new-password" />
      </Field>
      <Field label="Repositories">
        <select className={input} value={all ? "all" : "listed"} onChange={(e) => setAll(e.target.value === "all")}>
          <option value="listed">Only the ones listed</option>
          <option value="all">All the token can see, reading only</option>
        </select>
      </Field>
      {all ? (
        <p className="text-[13px] text-warning">
          Anyone who can create an app in a trusted GitOps namespace of the clusters below can point it at any repository this token can see, and read its commit and {word} titles. List the
          repositories instead where you can. This choice never opens {word}s
        </p>
      ) : (
        <Field label="Only For" hint="Organisations, groups or repositories, separated by commas">
          <input className={input} value={owners} onChange={(e) => setOwners(e.target.value)} placeholder="acme, platform/deploy" spellCheck={false} required />
        </Field>
      )}
      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium">Clusters That May Use It</span>
        {listed.length === 0 && <p className="text-sm text-muted">{read ? "No clusters are connected yet" : "Reading the clusters"}</p>}
        {listed.map((c) => (
          <label key={c.id} className="flex items-center gap-2.5 text-sm">
            <input
              type="checkbox"
              className="h-4 w-4 shrink-0 accent-[var(--accent)]"
              checked={chosen.includes(c.id)}
              onChange={(e) => setChosen((now) => (e.target.checked ? [...now, c.id] : now.filter((id) => id !== c.id)))}
            />
            {c.name}
          </label>
        ))}
        <span className={`text-[13px] ${chosen.length === 0 ? "text-warning" : "text-subtle"}`}>
          {chosen.length === 0 ? "With no cluster chosen the connection is saved and not used" : "Only GitOps apps of these clusters lead KubeiQ to this token"}
        </span>
      </div>
      <Field label="Only For Namespaces" hint="Optional. The namespaces of the workloads, separated by commas. Empty: every namespace of those clusters">
        <input className={input} value={namespaces} onChange={(e) => setNamespaces(e.target.value)} placeholder="shop, payments" spellCheck={false} />
      </Field>
      {!all && (
        <div className="flex flex-col gap-1.5">
          <Switch checked={pulls} onChange={setPulls} label={pulls ? `May open ${word}s` : `Does not open ${word}s`} />
          <p className="text-[13px] text-subtle">
            When on, an editor can have Cluster Doctor open a {word} with a fix for a workload that Git delivers. KubeiQ never merges, and never pushes to an existing branch
          </p>
        </div>
      )}
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      )}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Saving" : connection ? "Save Connection" : "Add Connection"}
        </button>
        {canCancel && (
          <button type="button" className={secondaryButton} onClick={onDone}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}

/** Which namespaces of a cluster hold the GitOps apps KubeiQ believes about their repository. */
function TrustForm({ clusters }: { clusters: Cluster[] }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const trust = useQuery({ queryKey: TRUST_KEY, queryFn: gitApi.trust });
  const [cluster, setCluster] = useState(clusters[0]?.id ?? "");
  const [draft, setDraft] = useState<Record<string, string>>({});
  const saved = trust.data?.find((t) => t.cluster_id === cluster)?.namespaces ?? DEFAULT_TRUSTED;
  const text = draft[cluster] ?? saved.join(", ");
  const save = useMutation({
    mutationFn: () => gitApi.saveTrust(cluster, words(text)),
    onSuccess: () => {
      toast("Saved the trusted namespaces");
      setDraft((now) => Object.fromEntries(Object.entries(now).filter(([id]) => id !== cluster)));
      queryClient.invalidateQueries({ queryKey: TRUST_KEY });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  return (
    <form onSubmit={submit} className="flex max-w-md flex-col gap-4 border-t border-border pt-6">
      <div className="flex flex-col gap-1.5">
        <h2 className="font-semibold">Trusted GitOps Namespaces</h2>
        <p className="text-[13px] text-subtle">
          An Argo CD or Flux app names its own repository, so KubeiQ uses a connection only for apps in these namespaces. Add a namespace only when everyone who can create apps or sources in it
          may see the repositories your connections cover
        </p>
      </div>
      <Field label="Cluster">
        <select className={input} value={cluster} onChange={(e) => setCluster(e.target.value)}>
          {clusters.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Namespaces" hint="Separated by commas. The usual ones are argocd and flux-system">
        <input className={input} value={text} onChange={(e) => setDraft((now) => ({ ...now, [cluster]: e.target.value }))} placeholder="argocd, flux-system" spellCheck={false} />
      </Field>
      {(trust.error || save.error) && (
        <p role="alert" className="text-sm text-danger">
          {(save.error ?? trust.error)?.message}
        </p>
      )}
      <div>
        <button type="submit" className={primaryButton} disabled={save.isPending || !cluster || trust.isPending}>
          {save.isPending ? "Saving" : "Save Namespaces"}
        </button>
      </div>
    </form>
  );
}
