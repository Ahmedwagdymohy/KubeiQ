"use client";

import { useCallback } from "react";

import { useMe } from "@/hooks/use-me";

/**
 * Whether the user may accept a security risk here: those who may edit the namespace. Accepting
 * changes nothing in the cluster, so unlike `useAccess().can("edit")` it does not wait for the
 * Cluster Changes switch. `namespace: null` asks for the whole cluster.
 */
export function useMayAccept() {
  const me = useMe().data;
  return useCallback(
    (cluster: string, namespace: string | null) =>
      Boolean(me) &&
      (me!.role === "admin" ||
        me!.access.some(
          (a) =>
            a.cluster_id === cluster &&
            a.permissions.includes("edit") &&
            (a.namespaces === null || (namespace !== null && a.namespaces.includes(namespace))),
        )),
    [me],
  );
}
