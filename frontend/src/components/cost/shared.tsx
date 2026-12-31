"use client";

import type { ReactNode } from "react";

import type { CostBasis } from "@/lib/api";

/** Money as the reader's locale writes it. Small amounts keep their cents. */
export function money(value: number, currency: string): string {
  const digits = Math.abs(value) >= 100 ? 0 : 2;
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency, maximumFractionDigits: digits, minimumFractionDigits: digits }).format(value);
  } catch {
    return `${value.toFixed(digits)} ${currency}`;
  }
}

export const share = (value: number) => `${Math.round(value * 100)}%`;

const BASIS: Record<CostBasis, [string, string]> = {
  list: ["List price", "The public on-demand price of this instance type in its region"],
  generic: ["Generic rate", "KubeiQ does not know this node's price: it uses the per-core and per-GB rates in Prices"],
  custom: ["Your prices", "From the price sheet an admin filled in"],
  opencost: ["OpenCost", "Read from the OpenCost running in this cluster"],
  mixed: ["Mixed", "Part of this rests on list prices and part on generic rates or your own prices"],
};

export const basisLabel = (basis: CostBasis) => BASIS[basis][0];

/** What a number rests on. Every amount on these pages carries one. */
export function BasisTag({ basis }: { basis: CostBasis }) {
  const [label, title] = BASIS[basis];
  return (
    <span title={title} className="inline-flex h-5 w-fit shrink-0 items-center rounded bg-surface-2 px-1.5 text-xs font-medium text-muted">
      {label}
    </span>
  );
}

export function Card({ title, children, className = "" }: { title: string; children: ReactNode; className?: string }) {
  return (
    <section className={`flex flex-col gap-2 rounded-lg border border-border p-4 ${className}`}>
      <h2 className="text-sm font-medium text-muted">{title}</h2>
      {children}
    </section>
  );
}

export function Figure({ children }: { children: ReactNode }) {
  return <span className="text-3xl font-semibold tabular-nums tracking-tight">{children}</span>;
}

/** A part of a whole as a thin bar; the figure is always written beside it. */
export function ShareBar({ value, tone = "bg-accent" }: { value: number; tone?: string }) {
  return (
    <span aria-hidden className="block h-1.5 w-full overflow-hidden rounded-full bg-surface-2">
      <span className={`block h-full rounded-full ${tone}`} style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} />
    </span>
  );
}

export const TH = "px-3 py-2 text-left text-xs font-medium text-subtle";
export const TD = "px-3 py-2.5 align-top text-sm";
export const OUTLINED = "h-9 rounded-lg border border-control px-3.5 text-sm font-medium transition-colors hover:bg-surface disabled:opacity-60";
export const PRIMARY = "h-9 rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink transition-colors hover:bg-accent-strong disabled:opacity-60";
export const INPUT = "h-9 rounded-lg border border-control bg-bg px-3 text-sm";
