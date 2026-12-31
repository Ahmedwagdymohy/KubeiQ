"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { useToast } from "@/components/toast";
import { Spinner, TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { type RunningImage, type SbomFormat, type SignatureState, type SignerIn, supplyApi } from "@/lib/security-api";

const STATES: Record<SignatureState, { label: string; tone: string }> = {
  verified: { label: "Signed", tone: "text-healthy" },
  unsigned: { label: "Not signed", tone: "text-danger" },
  other_digest: { label: "Tag signed, not what runs", tone: "text-warning" },
  untrusted: { label: "Signed by someone else", tone: "text-danger" },
  no_signer: { label: "No signer saved", tone: "text-subtle" },
  unreadable: { label: "Could not be checked", tone: "text-warning" },
};
/** An SBOM is made on request: KubeiQ pulls the image, so the buttons say when one is on its way. */
function SbomButtons({ cluster, image }: { cluster: string; image: string }) {
  const toast = useToast();
  const make = useMutation({
    mutationFn: (format: SbomFormat) => supplyApi.sbom(cluster, image, format).then((data) => ({ data, format })),
    onSuccess: ({ data, format }) => {
      const name = (image.split("@")[0].split("/").pop() ?? "image").split(":")[0];
      const url = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `${name}.${format === "cyclonedx" ? "cdx" : "spdx"}.json`;
      link.click();
      URL.revokeObjectURL(url);
    },
    onError: (e) => toast.error((e as Error).message),
  });
  if (make.isPending) return <span className="text-sm text-subtle">Reading the image</span>;
  return (
    <span className="flex gap-3 text-sm">
      <button type="button" className="text-accent hover:underline" onClick={() => make.mutate("cyclonedx")}>
        CycloneDX
      </button>
      <button type="button" className="text-accent hover:underline" onClick={() => make.mutate("spdx-json")}>
        SPDX
      </button>
    </span>
  );
}

const FIELD = "h-9 rounded-lg border border-control bg-bg px-2.5 text-sm outline-none focus:border-accent";
const BUTTON = "flex h-9 items-center gap-2 rounded-lg border border-control px-3 text-sm font-medium transition-colors hover:bg-surface disabled:opacity-60";

function Signature({ image }: { image: RunningImage }) {
  if (!image.check) return <span className="text-subtle">Not checked</span>;
  const state = STATES[image.check.state];
  return (
    <span className="flex flex-col">
      <span className={`font-medium ${state.tone}`}>
        {state.label}
        {image.check.state === "verified" && image.check.signer ? ` by ${image.check.signer}` : ""}
      </span>
      {(image.check.state === "unreadable" || image.check.state === "other_digest") && image.check.detail && <span className="break-words text-xs text-subtle">{image.check.detail}</span>}
    </span>
  );
}

/** Who may sign which images. A public key or a keyless identity; neither is a secret. */
function Signers() {
  const queryClient = useQueryClient();
  const me = useMe();
  const admin = me.data?.role === "admin";
  const signers = useQuery({ queryKey: ["supply-signers"], queryFn: supplyApi.signers });
  const [keyless, setKeyless] = useState(false);
  const [form, setForm] = useState<SignerIn>({ name: "", images: "", public_key: "", identity: "", issuer: "", transparency_log: true });
  const done = () => {
    void queryClient.invalidateQueries({ queryKey: ["supply-signers"] });
    void queryClient.invalidateQueries({ queryKey: ["security-supply"] });
  };
  const add = useMutation({
    mutationFn: () => supplyApi.addSigner(keyless ? { ...form, public_key: null } : { ...form, identity: null, issuer: null }),
    onSuccess: () => {
      setForm({ name: "", images: "", public_key: "", identity: "", issuer: "", transparency_log: true });
      done();
    },
  });
  const remove = useMutation({ mutationFn: supplyApi.removeSigner, onSuccess: done });
  const set = (key: keyof SignerIn, value: string | boolean) => setForm((f) => ({ ...f, [key]: value }));
  const ready = form.name.trim() && form.images.trim() && (keyless ? form.identity?.trim() && form.issuer?.trim() : form.public_key?.trim());

  return (
    <section className="flex flex-col gap-3">
      <div>
        <h2 className="text-base font-semibold">Trusted signers</h2>
        <p className="text-sm text-muted">An image counts as signed only when one of these signed it. A signer covers one repository, or every repository under a path ending in a slash.</p>
      </div>
      {(signers.data ?? []).length > 0 && (
        <ul className="flex flex-col overflow-hidden rounded-lg border border-border text-sm">
          {signers.data!.map((s) => (
            <li key={s.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border/70 px-4 py-2.5 first:border-t-0">
              <span className="font-medium">{s.name}</span>
              <span className="font-mono text-xs text-muted">{s.images}</span>
              <span className="mr-auto text-subtle">{s.public_key ? "Public key" : `${s.identity} (${s.issuer})`}</span>
              {admin && (
                <button type="button" onClick={() => remove.mutate(s.id)} disabled={remove.isPending} className="text-sm text-muted hover:text-danger">
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {admin ? (
        <form
          className="flex max-w-2xl flex-col gap-3 rounded-lg border border-border p-4"
          onSubmit={(e) => {
            e.preventDefault();
            add.mutate();
          }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-muted">Name</span>
              <input value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="Platform team" maxLength={80} className={FIELD} />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-muted">Images</span>
              <input value={form.images} onChange={(e) => set("images", e.target.value)} placeholder="ghcr.io/your-org/" maxLength={300} className={`${FIELD} font-mono`} />
            </label>
          </div>
          <div className="flex gap-4 text-sm">
            <label className="flex items-center gap-2">
              <input type="radio" checked={!keyless} onChange={() => setKeyless(false)} className="accent-accent" /> Public key
            </label>
            <label className="flex items-center gap-2">
              <input type="radio" checked={keyless} onChange={() => setKeyless(true)} className="accent-accent" /> Keyless identity
            </label>
          </div>
          {keyless ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-muted">Identity</span>
                <input value={form.identity ?? ""} onChange={(e) => set("identity", e.target.value)} placeholder="https://github.com/your-org/app/.github/workflows/release.yml@refs/heads/main" className={`${FIELD} font-mono`} />
              </label>
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-muted">Issuer</span>
                <input value={form.issuer ?? ""} onChange={(e) => set("issuer", e.target.value)} placeholder="https://token.actions.githubusercontent.com" className={`${FIELD} font-mono`} />
              </label>
            </div>
          ) : (
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-muted">Public key (the contents of cosign.pub)</span>
              <textarea value={form.public_key ?? ""} onChange={(e) => set("public_key", e.target.value)} rows={4} spellCheck={false} placeholder="-----BEGIN PUBLIC KEY-----" className="rounded-lg border border-control bg-bg px-2.5 py-2 font-mono text-xs outline-none focus:border-accent" />
            </label>
          )}
          <label className="flex items-center gap-2 text-sm text-muted">
            <input type="checkbox" checked={form.transparency_log} onChange={(e) => set("transparency_log", e.target.checked)} className="accent-accent" />
            Signatures must be in the public transparency log
          </label>
          {add.error && <p className="text-sm text-danger">{add.error.message}</p>}
          <button type="submit" disabled={!ready || add.isPending} className="flex h-9 w-fit items-center rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink hover:bg-accent-strong disabled:opacity-60">
            Add signer
          </button>
        </form>
      ) : (
        (signers.data ?? []).length === 0 && <p className="text-sm text-subtle">An admin adds the signers.</p>
      )}
    </section>
  );
}

/** What image makers say does not affect their image (OpenVEX). Lowers those vulnerabilities, removes none. */
function Vex() {
  const queryClient = useQueryClient();
  const me = useMe();
  const admin = me.data?.role === "admin";
  const documents = useQuery({ queryKey: ["supply-vex"], queryFn: supplyApi.vex });
  const done = () => {
    void queryClient.invalidateQueries({ queryKey: ["supply-vex"] });
    void queryClient.invalidateQueries({ queryKey: ["security-vulnerabilities"] });
    void queryClient.invalidateQueries({ queryKey: ["security-supply"] });
  };
  const add = useMutation({ mutationFn: async (file: File) => supplyApi.addVex(await file.text()), onSuccess: done });
  const remove = useMutation({ mutationFn: supplyApi.removeVex, onSuccess: done });
  return (
    <section className="flex flex-col gap-3">
      <div>
        <h2 className="text-base font-semibold">VEX documents</h2>
        <p className="max-w-3xl text-sm text-muted">
          An image&apos;s maker can state that a vulnerability does not affect it, in an OpenVEX file. Vulnerabilities a document settles move to the end of the list
          and say why. None is removed.
        </p>
      </div>
      {(documents.data ?? []).length > 0 && (
        <ul className="flex flex-col overflow-hidden rounded-lg border border-border text-sm">
          {documents.data!.map((d) => (
            <li key={d.document} className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border/70 px-4 py-2.5 first:border-t-0">
              <span className="min-w-0 truncate font-medium" title={d.name}>{d.author}</span>
              <span className="text-muted">
                {d.statements} {d.statements === 1 ? "statement" : "statements"}, {d.settled} settled
              </span>
              <span className="mr-auto text-subtle">
                Added by {d.uploaded_by} <TimeAgo value={d.created_at} />
              </span>
              {admin && (
                <button type="button" onClick={() => remove.mutate(d.document)} disabled={remove.isPending} className="text-sm text-muted hover:text-danger">
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {admin && (
        <label className={`${BUTTON} w-fit cursor-pointer`}>
          {add.isPending ? "Reading" : "Add an OpenVEX file"}
          <input
            type="file"
            accept="application/json,.json"
            className="sr-only"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) add.mutate(file);
              e.target.value = "";
            }}
          />
        </label>
      )}
      {add.error && <p className="text-sm text-danger">{add.error.message}</p>}
    </section>
  );
}

/** Supply chain: the images running now, who signed them, and what is inside them. */
export function SupplyView({ cluster }: { cluster: string }) {
  const queryClient = useQueryClient();
  const data = useQuery({ queryKey: ["security-supply", cluster], queryFn: () => supplyApi.get(cluster) });
  const verify = useMutation({
    mutationFn: () => supplyApi.verify(cluster),
    onSuccess: (out) => queryClient.setQueryData(["security-supply", cluster], out),
  });
  const [text, setText] = useState("");
  const [only, setOnly] = useState<"all" | "problems" | "tags">("all");
  const q = text.trim().toLowerCase();
  const images = useMemo(
    () =>
      (data.data?.images ?? []).filter((i) => {
        if (q && !`${i.image} ${i.namespaces.join(" ")}`.toLowerCase().includes(q)) return false;
        if (only === "problems") return i.check?.state === "unsigned" || i.check?.state === "untrusted" || i.check?.state === "other_digest";
        if (only === "tags") return !i.pinned;
        return true;
      }),
    [data.data, q, only],
  );

  if (data.isPending) return <p className="text-sm text-muted">Reading the running images</p>;
  if (data.error) return <p className="text-sm text-danger">{data.error.message}</p>;
  const all = data.data.images;
  const checked = all.filter((i) => i.check);
  const count = (state: SignatureState) => all.filter((i) => i.check?.state === state).length;
  const byTag = all.filter((i) => !i.pinned).length;

  return (
    <div className="flex flex-col gap-8">
      <section className="flex flex-col gap-4">
        {data.data.problem && <p className="rounded-lg bg-danger-soft px-4 py-3 text-sm text-danger">The cluster could not be read: {data.data.problem}</p>}
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
          <span>
            <span className="font-semibold tabular-nums">{all.length}</span> <span className="text-muted">{all.length === 1 ? "image runs" : "images run"}</span>
          </span>
          <span>
            <span className={`font-semibold tabular-nums ${byTag ? "text-warning" : ""}`}>{byTag}</span> <span className="text-muted">named by tag, not digest</span>
          </span>
          {checked.length > 0 && (
            <>
              <span>
                <span className="font-semibold tabular-nums text-healthy">{count("verified")}</span> <span className="text-muted">signed</span>
              </span>
              <span>
                <span className={`font-semibold tabular-nums ${count("unsigned") + count("untrusted") ? "text-danger" : ""}`}>{count("unsigned") + count("untrusted") + count("other_digest")}</span>{" "}
                <span className="text-muted">not signed by a trusted signer</span>
              </span>
            </>
          )}
          {data.data.can_verify && (
            <button type="button" onClick={() => verify.mutate()} disabled={verify.isPending || data.data.signers === 0} className={`${BUTTON} ml-auto`} title={data.data.signers === 0 ? "Add a signer first" : undefined}>
              {verify.isPending && <Spinner />}
              {verify.isPending ? "Verifying" : checked.length ? "Verify again" : "Verify signatures"}
            </button>
          )}
        </div>
        {verify.error && <p className="text-sm text-danger">{verify.error.message}</p>}
        {data.data.signers === 0 && <p className="text-sm text-subtle">No signer is saved yet, so no signature can be trusted. Add one below.</p>}

        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="Show" value={only} onChange={(e) => setOnly(e.target.value as typeof only)} className="h-8 rounded-lg border border-control bg-bg px-2 text-sm outline-none focus:border-accent">
            <option value="all">All images</option>
            <option value="problems">Not signed by a trusted signer</option>
            <option value="tags">Named by tag</option>
          </select>
          <input type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Find an image or namespace" aria-label="Find an image or namespace" className="h-8 w-60 rounded-lg border border-control bg-bg px-2.5 text-sm outline-none focus:border-accent" />
        </div>

        <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
          {images.length === 0 && <li className="px-4 py-6 text-sm text-muted">{all.length === 0 ? "No running pods here" : "Nothing matches these filters"}</li>}
          {images.map((i) => (
            <li key={`${i.image} ${i.digest}`} className="grid gap-x-4 gap-y-1 border-t border-border/70 px-4 py-3 text-sm first:border-t-0 md:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)_auto] md:items-center">
              <span className="flex min-w-0 flex-col">
                <span className="truncate font-mono text-[13px]" title={i.image}>{i.image}</span>
                <span className="truncate text-xs text-subtle">
                  {i.pods} {i.pods === 1 ? "pod" : "pods"} in {i.namespaces.join(", ")}
                  {!i.pinned && " · named by tag"}
                  {!i.digest && " · not pulled yet"}
                </span>
              </span>
              <Signature image={i} />
              <SbomButtons cluster={cluster} image={i.image} />
            </li>
          ))}
        </ul>
        <p className="text-xs text-subtle">
          An SBOM is read from the image&apos;s registry when you ask for it, which can take a minute. Signatures are verified with Cosign {data.data.cosign} against
          the digest each node pulled.
        </p>
      </section>
      <Signers />
      <Vex />
    </div>
  );
}
