"use client";

import Link from "next/link";
import type { ComponentProps } from "react";

import { useProducts } from "@/hooks/use-products";

/**
 * A link to a page that may belong to a product that is not turned on (ADR 0037). Then an action
 * ("Open Map") is not there at all, and a name stays as text: give those the `plain` class.
 */
export function ProductLink({ href, plain, children, ...link }: Omit<ComponentProps<typeof Link>, "href"> & { href: string | null; plain?: string }) {
  const to = useProducts().to(href);
  if (!to) return plain === undefined ? null : <span className={plain}>{children}</span>;
  return (
    <Link href={to} {...link}>
      {children}
    </Link>
  );
}
