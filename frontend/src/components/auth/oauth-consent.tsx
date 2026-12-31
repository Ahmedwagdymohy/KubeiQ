"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { useMemo } from "react";

import { Logo } from "@/components/logo";
import { primaryButton, secondaryButton } from "@/components/settings/fields";
import { Spinner } from "@/components/ui";
import { mcp, type OAuthAsk } from "@/lib/mcp";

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
  const decide = useMutation({
    mutationFn: (allow: boolean) => mcp.decide(ask, allow),
    onSuccess: ({ redirect_to }) => window.location.assign(redirect_to),
  });
  const leaving = decide.isPending || decide.isSuccess;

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
        {consent.data && (
          <>
            <div className="flex flex-col gap-1.5">
              <h1 className="break-words text-lg font-semibold">Allow {consent.data.client_name} to read your clusters?</h1>
              <p className="text-sm text-muted">
                It acts as <span className="font-medium text-fg">{consent.data.username}</span> and sees what you see. The tool gave this
                name itself: allow it only if you started this from a tool you trust.
              </p>
            </div>
            <Scope title="It can" items={CAN} />
            <Scope title="It cannot" items={CANNOT} />
            <p className="text-sm text-muted">
              You go back to <span className="font-medium text-fg">{consent.data.returns_to}</span>. KubeiQ asks again after{" "}
              {consent.data.connected_days} days, and you can remove the tool any time in Settings, API Tokens.
            </p>
            {decide.error && (
              <p role="alert" className="break-words text-sm text-danger">
                {decide.error.message}
              </p>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              <button type="button" className={secondaryButton} disabled={leaving} onClick={() => decide.mutate(false)}>
                Cancel
              </button>
              <button type="button" className={primaryButton} disabled={leaving} onClick={() => decide.mutate(true)}>
                {leaving ? "Connecting" : "Allow"}
              </button>
            </div>
          </>
        )}
      </div>
    </main>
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
