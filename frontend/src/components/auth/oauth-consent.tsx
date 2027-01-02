"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { useMemo, useState, type FormEvent, type ReactNode } from "react";

import { Logo } from "@/components/logo";
import { Field, input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { Spinner, TimeAgo } from "@/components/ui";
import { mcp, type OAuthAsk, type Proof } from "@/lib/mcp";

const CAN = [
  "Read the clusters and namespaces your projects cover, with secrets masked",
  "Start investigations and read their results",
  "Propose a fix, which a person reviews and applies in KubeiQ",
];
const CANNOT = [
  "Change a cluster, open a terminal or read container files",
  "Open or change settings, users, projects or the activity log",
  "Read the value of a Secret",
];
/** What an admin types before Allow works. A link someone sent must not be one click away. */
const PROOF: Partial<Record<Proof, { label: string; hint: string; code?: boolean }>> = {
  password: { label: "Your password", hint: "Admins confirm who they are before a tool can read as them" },
  master_key: { label: "Master key", hint: "Admins confirm who they are before a tool can read as them" },
  code: { label: "Code from your authenticator app", hint: "Admins confirm who they are before a tool can read as them", code: true },
};

/**
 * The page an AI tool sends its user to (ADR 0054). The server checks the request before
 * anything is shown; this page only shows what the server says and passes on a yes or a no.
 * It never builds the address to go back to: the server returns it.
 */
export function OAuthConsent() {
  const params = useSearchParams();
  const ask = useMemo<OAuthAsk>(
    () => ({
      client_id: params.get("client_id") ?? "",
      redirect_uri: params.get("redirect_uri") ?? "",
      response_type: params.get("response_type") ?? "",
      code_challenge: params.get("code_challenge") ?? "",
      code_challenge_method: params.get("code_challenge_method") ?? "",
      state: params.get("state") ?? undefined,
      resource: params.get("resource") ?? undefined,
    }),
    [params],
  );
  const consent = useQuery({
    queryKey: ["oauth", "consent", ask],
    queryFn: () => mcp.consent(ask),
    retry: false,
    staleTime: Infinity,
  });
  const [typed, setTyped] = useState("");
  const proof = consent.data ? PROOF[consent.data.proof] : undefined;
  const refused = consent.data?.proof === "refused";
  const decide = useMutation({
    mutationFn: (allow: boolean) =>
      mcp.decide(ask, allow, allow && proof ? (proof.code ? { code: typed.trim() } : { password: typed }) : undefined),
    onSuccess: ({ redirect_to }) => {
      if (redirect_to) window.location.assign(redirect_to);
    },
    onError: () => setTyped(""),
  });
  const leaving = decide.isPending || (decide.isSuccess && decide.data.redirect_to !== null);
  const cancelled = decide.isSuccess && decide.data.redirect_to === null;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    decide.mutate(true);
  };

  return (
    <main className="flex min-h-dvh flex-1 items-center justify-center bg-frame p-6">
      <div className="flex w-full max-w-md flex-col gap-6 rounded-xl border border-border bg-bg p-7">
        <Logo />
        {consent.isPending && (
          <span role="status" aria-label="Checking the request" className="py-6">
            <Spinner />
          </span>
        )}
        {consent.error && (
          <div className="flex flex-col gap-2">
            <h1 className="text-lg font-semibold">This request cannot be used</h1>
            <p role="alert" className="break-words text-sm text-muted">
              {consent.error.message}
            </p>
            <p className="text-sm text-subtle">Nothing was connected. You can close this page.</p>
          </div>
        )}
        {cancelled && (
          <div className="flex flex-col gap-2">
            <h1 className="text-lg font-semibold">Nothing was connected</h1>
            <p className="text-sm text-muted">You can close this page.</p>
          </div>
        )}
        {consent.data && !cancelled && (
          <form onSubmit={submit} className="flex flex-col gap-6">
            <div className="flex flex-col gap-1.5">
              <h1 className="break-words text-lg font-semibold">Allow {consent.data.client_name} to read your clusters?</h1>
              <p className="text-sm text-muted">
                It acts as <span className="font-medium text-fg">{consent.data.username}</span> and sees what you see.
              </p>
            </div>
            <dl className="flex flex-col gap-2 rounded-lg bg-surface p-3 text-sm">
              <Fact term="Name">
                <span className="break-words">{consent.data.client_name}</span>
                <span className="block text-[13px] text-subtle">The tool chose this name itself. KubeiQ cannot check it</span>
              </Fact>
              <Fact term="Registered">
                <TimeAgo value={consent.data.registered_at} />
              </Fact>
              <Fact term="Returns to">
                <span className="break-all">{consent.data.returns_to}</span>
              </Fact>
            </dl>
            <p className={`text-sm ${consent.data.stays_here ? "text-muted" : "text-warning"}`}>
              {consent.data.stays_here
                ? "Allow it only if you started this yourself, from a tool on this computer, a moment ago."
                : `This tool runs on a website, ${consent.data.returns_to}. Allow it only if you started this yourself on that site a moment ago, not because a link or a message brought you here.`}
            </p>
            <Scope title="It can" items={CAN} />
            <Scope title="It cannot" items={CANNOT} />
            <p className="text-sm text-muted">
              KubeiQ asks again after {consent.data.connected_days} days, and you can remove the tool any time in Settings, API Tokens.
            </p>
            {proof && (
              <Field label={proof.label} hint={proof.hint}>
                <input
                  className={input}
                  type={proof.code ? "text" : "password"}
                  inputMode={proof.code ? "numeric" : undefined}
                  autoComplete={proof.code ? "one-time-code" : "current-password"}
                  value={typed}
                  onChange={(event) => setTyped(event.target.value)}
                  maxLength={proof.code ? 64 : 256}
                  required
                />
              </Field>
            )}
            {refused && (
              <p className="text-sm text-muted">
                You are an admin who signs in with Google or a company account, so you cannot allow a tool here. Ask an admin who has a
                password in KubeiQ, or sign in with the master key.
              </p>
            )}
            {decide.error && (
              <p role="alert" className="break-words text-sm text-danger">
                {decide.error.message}
              </p>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              <button type="button" className={secondaryButton} disabled={leaving} onClick={() => decide.mutate(false)}>
                Cancel
              </button>
              <button type="submit" className={primaryButton} disabled={leaving || refused}>
                {leaving ? "Connecting" : "Allow"}
              </button>
            </div>
          </form>
        )}
      </div>
    </main>
  );
}

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[6.5rem_minmax(0,1fr)] gap-3">
      <dt className="text-subtle">{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Scope({ title, items }: { title: string; items: string[] }) {
  return (
    <div className="flex flex-col gap-1.5">
      <h2 className="text-sm font-medium text-muted">{title}</h2>
      <ul className="flex list-disc flex-col gap-1 pl-5 text-sm">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </div>
  );
}
