"use client";

import { useMemo } from "react";

import { useMe } from "@/hooks/use-me";
import type { Me, Permission } from "@/lib/api";

/** These work without the Cluster Changes switch; every other permission changes the cluster. */
const WITHOUT_CHANGES = new Set<Permission>(["read", "logs", "investigate", "notes"]);

/** `namespace: null` means every namespace, or an object outside them. */
function can(me: Me | undefined, permission: Permission, cluster: string | null, namespace: string | null): boolean {
  if (!me || (!me.changes_enabled && !WITHOUT_CHANGES.has(permission))) return false;
  if (me.role === "admin") return true;
  return me.access.some(
    (a) =>
      a.cluster_id === cluster &&
      a.permissions.includes(permission) &&
      (a.namespaces === null || (namespace !== null && a.namespaces.includes(namespace))),
  );
}

/**
 * What the signed-in user may do, to hide the rest. The server checks every request itself
 * (ADR 0036). `somewhere` asks for at least one namespace of a cluster, or of any cluster.
 */
export function useAccess() {
  const me = useMe().data;
  return useMemo(
    () => ({
      can: (permission: Permission, cluster: string | null, namespace: string | null) => can(me, permission, cluster, namespace),
      somewhere: (permission: Permission, cluster?: string | null) =>
        me?.role === "admin" ||
        Boolean(me?.access.some((a) => a.permissions.includes(permission) && (cluster === undefined || a.cluster_id === cluster))),
    }),
    [me],
  );
}
