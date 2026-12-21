"use client";

import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";

import { api } from "@/lib/api";

/**
 * The name people gave a cluster, for anywhere an id would otherwise show ("upload:x/ctx").
 * Falls back to the id without its source prefix for clusters that were removed.
 */
export function useClusterName() {
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  return useCallback(
    (id: string | null | undefined) => {
      if (!id) return "";
      return clusters.data?.find((c) => c.id === id)?.name ?? id.replace(/^[a-z]+:/, "").split("/").pop() ?? id;
    },
    [clusters.data],
  );
}
