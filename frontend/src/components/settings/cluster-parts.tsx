"use client";

import type { ReactNode } from "react";

import { dangerAction } from "@/components/settings/fields";
import { apiOrigin } from "@/lib/api";

/** connect.sh as KubeiQ serves it: always the version that matches this server (ADR 0014). */
export const connectUrl = () => `${apiOrigin()}/api/v1/connect.sh`;

/** One source of clusters: a kubeconfig file, or a part of a cloud. */
export function SourceCard({
  title,
  kind,
  mono = false,
  removing = false,
  onRemove,
  children,
}: {
  title: string;
  kind: string;
  mono?: boolean;
  removing?: boolean;
  onRemove?: () => void;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-bg px-4 py-3">
      <div className="flex items-start justify-between gap-4">
        <div className="flex min-w-0 flex-col">
          <span className="text-sm font-medium">{title}</span>
          <span className={`truncate text-xs text-subtle ${mono ? "font-mono" : ""}`}>{kind}</span>
        </div>
        {onRemove && (
          <button
            type="button"
            onClick={onRemove}
            disabled={removing}
            className={`shrink-0 ${dangerAction}`}
          >
            {removing ? "Removing" : "Remove"}
          </button>
        )}
      </div>
      {children}
    </div>
  );
}

/** A numbered step in an add flow. */
export function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <div className="flex gap-3">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-surface-2 text-xs font-semibold text-muted">
        {n}
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <span className="pt-0.5 text-sm font-medium">{title}</span>
        {children}
      </div>
    </div>
  );
}
