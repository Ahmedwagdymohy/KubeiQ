"use client";

import { useAccess } from "@/hooks/use-access";

/** Whether the user may create and edit objects in this cluster and namespace right now. */
export function useCanEdit(clusterId: string, namespace: string | null) {
  return useAccess().can("edit", clusterId, namespace);
}
