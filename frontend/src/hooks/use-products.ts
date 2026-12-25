"use client";

import { useMemo } from "react";

import { useMe } from "@/hooks/use-me";
import type { ProductId } from "@/lib/api";
import { productOf } from "@/lib/products";

/**
 * Which products this KubeiQ runs (ADR 0037). The server says so with the signed-in user, so
 * until that answer is here no product is on: a link never shows and then goes away.
 */
export function useProducts() {
  const on = useMe().data?.products;
  return useMemo(() => {
    const has = (id: ProductId) => on?.includes(id) ?? false;
    return {
      /** False until the server has said which products are on. */
      known: on !== undefined,
      has,
      /** The address, or null when it is a page of a product that is off. */
      to: (href: string | null): string | null => {
        const product = href && productOf(href);
        return !product || has(product) ? href : null;
      },
    };
  }, [on]);
}
