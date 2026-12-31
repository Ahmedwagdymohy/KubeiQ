"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { api, type ImageRegistry } from "@/lib/api";
import { upsert } from "@/lib/upsert";

const KEY = ["settings", "registries"];

/** Settings › Image Registries: how security scans sign in to the registries of private images. */
export function RegistriesSection() {
  const registries = useQuery({ queryKey: KEY, queryFn: api.registries });
  // The registry in the form: one being edited, "new" for an empty form, or none.
  const [editing, setEditing] = useState<ImageRegistry | "new" | null>(null);
  const open = editing ?? (registries.data?.length === 0 ? "new" : null);
  return (
    <Section
      id="registries"
      title="Image Registries"
      description="Security scans sign in with these to read private images. KubeiQ never reads the pull secrets in your clusters"
    >
      <div className="flex flex-col gap-6">
        <QueryState query={registries} rows={2} title="The registries did not load" />
        {registries.data && registries.data.length > 0 && (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {registries.data.map((r) => (
              <Row key={r.host} registry={r} onEdit={() => setEditing(r)} onRemoved={() => setEditing((e) => (e !== "new" && e?.host === r.host ? null : e))} />
            ))}
          </ul>
        )}
        {registries.data && open === null && (
          <div>
            <button type="button" className={secondaryButton} onClick={() => setEditing("new")}>
              Add Registry
            </button>
          </div>
        )}
        {registries.data && open !== null && (
          <RegistryForm
            key={open === "new" ? "new" : open.host}
            registry={open === "new" ? null : open}
            canCancel={registries.data.length > 0}
            onDone={() => setEditing(null)}
          />
        )}
      </div>
    </Section>
  );
}

function Row({ registry, onEdit, onRemoved }: { registry: ImageRegistry; onEdit: () => void; onRemoved: () => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: () => api.removeRegistry(registry.host),
    onSuccess: () => {
      onRemoved();
      toast("Registry removed");
    },
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  return (
    <li className="flex items-center gap-4 px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">{registry.host}</p>
        <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
          <span className="truncate">User {registry.username}</span>
          <span>
            Saved <TimeAgo value={registry.updated_at} />
          </span>
        </p>
      </div>
      <button type="button" className={textAction} aria-label={`Edit ${registry.host}`} onClick={onEdit}>
        Edit
      </button>
      <button
        type="button"
        className={dangerAction}
        aria-label={`Remove ${registry.host}`}
        disabled={remove.isPending}
        onClick={async () => {
          if (await confirm({ title: `Remove ${registry.host}?`, text: "The next scan cannot read its private images", action: "Remove" })) remove.mutate();
        }}
      >
        Remove
      </button>
    </li>
  );
}

function RegistryForm({ registry, canCancel, onDone }: { registry: ImageRegistry | null; canCancel: boolean; onDone: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [host, setHost] = useState(registry?.host ?? "");
  const [username, setUsername] = useState(registry?.username ?? "");
  const [password, setPassword] = useState("");
  const keeps = registry !== null && username === registry.username;
  const save = useMutation({
    mutationFn: () => api.saveRegistry({ host, username, password: password || undefined }),
    onSuccess: (saved) => {
      toast(`Saved ${saved.host}. The next scan uses it`);
      // The saved one is in the list before the form closes.
      queryClient.setQueryData<ImageRegistry[]>(KEY, (now) => upsert(now, saved, (r) => r.host === saved.host));
      queryClient.invalidateQueries({ queryKey: KEY });
      onDone();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  return (
    <form onSubmit={submit} className="flex max-w-md flex-col gap-4" autoComplete="off">
      <h2 className="font-semibold">{registry ? `Edit ${registry.host}` : "Add a Registry"}</h2>
      <Field label="Registry" hint={registry ? undefined : "The host in front of the image name. Docker Hub is docker.io"}>
        <input className={input} value={host} onChange={(e) => setHost(e.target.value)} placeholder="ghcr.io" required disabled={registry !== null} spellCheck={false} />
      </Field>
      <Field label="Username">
        <input className={input} value={username} onChange={(e) => setUsername(e.target.value)} required maxLength={255} autoComplete="off" spellCheck={false} />
      </Field>
      <Field
        label="Password or Token"
        hint={keeps ? "Saved. Leave it empty to keep it" : "Use a token that can only read images. It is stored encrypted and never shown again"}
      >
        <input
          type="password"
          className={input}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required={!keeps}
          autoComplete="new-password"
        />
      </Field>
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      )}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Saving" : registry ? "Save Registry" : "Add Registry"}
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
