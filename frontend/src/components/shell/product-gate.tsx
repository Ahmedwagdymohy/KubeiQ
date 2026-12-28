"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { secondaryButton } from "@/components/settings/fields";
import { EmptyState } from "@/components/states";
import { useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import { productOf, PRODUCTS } from "@/lib/products";

/** The page of a product only when this KubeiQ runs it (ADR 0037), else a page that says so. */
export function ProductGate({ pathname, children }: { pathname: string; children: ReactNode }) {
  const products = useProducts();
  const admin = useMe().data?.role === "admin";
  const id = productOf(pathname);
  if (!id || products.has(id)) return children;
  // Not known yet: nothing, so neither page flashes.
  if (!products.known) return null;
  const product = PRODUCTS.find((p) => p.id === id)!;
  return (
    <EmptyState
      className="flex-1"
      icon={<product.icon width={24} height={24} />}
      title={`${product.name} Is Not Turned On`}
      text={
        admin ? (
          <>
            Whoever runs this KubeiQ chose its products. To turn this one on, add{" "}
            <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-xs">{id}</code> to{" "}
            <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-xs">KUBEIQ_PRODUCTS</code> on the server and restart it
          </>
        ) : (
          "Whoever runs this KubeiQ chose its products. Ask an admin if you need this one"
        )
      }
      action={
        <Link href="/" className={secondaryButton}>
          Back to Overview
        </Link>
      }
    />
  );
}
