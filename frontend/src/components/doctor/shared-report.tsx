"use client";

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { ReportBody } from "@/components/doctor/report-sheet";
import { Logo } from "@/components/logo";
import { secondaryButton } from "@/components/settings/fields";
import { SkeletonRows } from "@/components/states";
import { useHash } from "@/hooks/use-hash";
import { useHydrated } from "@/hooks/use-hydrated";
import { ApiError } from "@/lib/api";
import { openShared } from "@/lib/shared-report";

/**
 * The page behind a public link (ADR 0029): one stored copy of a report, for people without an
 * account. Everything in it is text; nothing is a link or runs.
 */
export function SharedReport() {
  const token = useHash().slice(1);
  const hydrated = useHydrated(); // the server never sees what is after the #
  const shared = useQuery({
    queryKey: ["shared-report", token],
    queryFn: () => openShared(token),
    enabled: hydrated && token !== "",
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
  });

  if (hydrated && (token === "" || (shared.error instanceof ApiError && shared.error.status === 404)))
    return (
      <Notice title="This Link Does Not Work">
        <p>It may have expired, or somebody turned it off. Ask the person who sent it for a new one</p>
      </Notice>
    );
  if (shared.error && !shared.isFetching)
    return (
      <Notice title="The Report Did Not Load">
        <p>{shared.error.message}</p>
        <button type="button" className={secondaryButton} onClick={() => shared.refetch()}>
          Try Again
        </button>
      </Notice>
    );

  const data = shared.data;
  return (
    <div className="flex-1 bg-frame sm:px-6 sm:py-10 print:bg-transparent print:p-0">
      <main className="mx-auto max-w-[820px] bg-bg px-5 py-6 sm:rounded-2xl sm:border sm:border-border sm:px-10 sm:py-9 print:max-w-none print:border-0 print:p-0">
        <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-border pb-5">
          <Logo />
          <span className="text-[13px] text-subtle">Shared report, read-only</span>
        </header>
        {data ? (
          <article className="text-[15px] leading-relaxed">
            <ReportBody report={data.report} />
            {data.leftOut > 0 && <p className="text-muted">And {data.leftOut} more issues that are not in this copy</p>}
            <footer className="mt-8 border-t border-border pt-4 text-[13px] text-subtle">
              A copy made on {data.report.made}. It does not change when the cluster does. IP addresses, user names, email
              addresses and commands were left out. This link works until{" "}
              {new Date(data.expiresAt).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
            </footer>
          </article>
        ) : (
          <div role="status" aria-label="Opening the report" className="pt-6">
            <SkeletonRows rows={8} />
          </div>
        )}
      </main>
    </div>
  );
}

function Notice({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="flex flex-1 items-start justify-center bg-frame p-4 sm:p-6 sm:pt-[14vh]">
      <div className="flex w-full max-w-[440px] flex-col gap-5 rounded-2xl border border-border bg-bg p-6 sm:p-8">
        <Logo />
        <div className="flex flex-col items-start gap-3 text-sm text-muted">
          <h1 className="text-xl font-semibold tracking-tight text-fg">{title}</h1>
          {children}
        </div>
      </div>
    </main>
  );
}
