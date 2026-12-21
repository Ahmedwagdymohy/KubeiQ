"use client";

import { useQuery } from "@tanstack/react-query";
import { useCallback, useSyncExternalStore } from "react";

import { api } from "@/lib/api";

const key = (cluster: string) => `kubeiq:confirmed:${cluster}`;
const listeners = new Set<() => void>();
const subscribe = (fn: () => void) => {
  listeners.add(fn);
  return () => void listeners.delete(fn);
};

/**
 * Production clusters ask for their name before a change (ADR 0009). The name is asked once per
 * browser session and cluster, then sent with each request that needs it.
 *
 * `name` is the name to type (null: not a production cluster), `confirm` what to send.
 */
export function useProductionConfirm(cluster: string) {
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const info = clusters.data?.find((c) => c.id === cluster);
  const name = info?.labels?.some((l) => l.name === "production") ? info.name : null;
  const stored = useSyncExternalStore(
    subscribe,
    () => sessionStorage.getItem(key(cluster)),
    () => null,
  );
  const remember = useCallback(
    (typed: string) => {
      sessionStorage.setItem(key(cluster), typed);
      listeners.forEach((fn) => fn());
    },
    [cluster],
  );
  const confirmed = name === null || stored === name;
  return { name, confirmed, confirm: name && stored === name ? stored : undefined, remember, loading: clusters.isPending };
}
