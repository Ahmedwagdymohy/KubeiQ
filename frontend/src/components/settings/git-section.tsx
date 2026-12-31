"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, Switch, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { gitApi, PROVIDER_NAME, pullWord, type GitConnection, type GitProvider } from "@/lib/git";

const KEY = ["settings", "git"];

const TOKEN_HELP: Record<GitProvider, string> = {
  github: "A fine-grained token for only these repositories. Reading needs Contents and Pull requests: Read. Opening pull requests needs both as Read and write",
  gitlab: "A project or group access token. Reading needs read_api. Opening merge requests needs api and the Developer role",
};

/** Settings › Git: the hosts KubeiQ may read commits from, and open pull requests on. */
export function GitSection() {
  const connections = useQuery({ queryKey: KEY, queryFn: gitApi.connections });
  const [editing, setEditing] = useState<GitConnection | null>(null);
  return (
    <Section
      id="git"
      title="Git"
      description="Connect GitHub or GitLab so an incident names the commit and pull request behind a change, and so a fix can be proposed as a pull request when you allow it. KubeiQ reads only the repositories your GitOps apps deliver from and never merges"
    >
      <div className="flex flex-col gap-6">
        <QueryState query={connections} rows={2} title="The Git connections did not load" />
        {connections.data && connections.data.length > 0 && (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {connections.data.map((c) => (
              <Row key={c.id} connection={c} onEdit={() => setEditing(c)} onRemoved={() => setEditing((e) => (e?.id === c.id ? null : e))} />
            ))}
          </ul>
        )}
        {connections.data && <ConnectionForm key={editing?.id ?? ""} connection={editing} onDone={() => setEditing(null)} />}
      </div>
    </Section>
  );
}

function Row({ connection, onEdit, onRemoved }: { connection: GitConnection; onEdit: () => void; onRemoved: () => void }) {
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
  const scope = connection.owners.length > 0 ? `Only ${connection.owners.join(", ")}` : "Every repository the token can see";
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
          <span>Token ends in {connection.token_hint}</span>
          {connection.login && <span>Signed in as {connection.login}</span>}
          <span>
            Saved <TimeAgo value={connection.updated_at} />
          </span>
        </p>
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

function ConnectionForm({ connection, onDone }: { connection: GitConnection | null; onDone: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState(connection?.name ?? "");
  const [provider, setProvider] = useState<GitProvider>(connection?.provider ?? "github");
  const publicHost = provider === "github" ? "github.com" : "gitlab.com";
  const [host, setHost] = useState(connection && connection.host !== "github.com" && connection.host !== "gitlab.com" ? connection.host : "");
  const [token, setToken] = useState("");
  const [owners, setOwners] = useState((connection?.owners ?? []).join(", "));
  const [pulls, setPulls] = useState(connection?.pull_requests ?? false);
  const sameHost = connection !== null && connection.provider === provider && connection.host === (host.trim().toLowerCase() || publicHost);
  const body = () => ({
    name,
    provider,
    host,
    token: token || undefined,
    owners: owners
      .split(/[\s,]+/)
      .map((o) => o.trim())
      .filter(Boolean),
    pull_requests: pulls,
  });
  const save = useMutation({
    mutationFn: () => (connection ? gitApi.editConnection(connection.id, body()) : gitApi.addConnection(body())),
    onSuccess: (saved) => {
      toast(`Saved ${saved.name}`);
      setToken("");
      if (connection) onDone();
      else {
        setName("");
        setOwners("");
        setHost("");
        setPulls(false);
      }
      queryClient.invalidateQueries({ queryKey: KEY });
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
      <Field label="Only For" hint="Organisations, groups or repositories, separated by commas. Empty: every repository the token can see on this host">
        <input className={input} value={owners} onChange={(e) => setOwners(e.target.value)} placeholder="acme, platform/deploy" spellCheck={false} />
      </Field>
      <div className="flex flex-col gap-1.5">
        <Switch checked={pulls} onChange={setPulls} label={pulls ? `May open ${word}s` : `Does not open ${word}s`} />
        <p className="text-[13px] text-subtle">
          When on, an editor can have Cluster Doctor open a {word} with a fix for a workload that Git delivers. KubeiQ never merges, and never pushes to an existing branch
        </p>
      </div>
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      )}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Saving" : "Save Connection"}
        </button>
        {connection && (
          <button type="button" className={secondaryButton} onClick={onDone}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
