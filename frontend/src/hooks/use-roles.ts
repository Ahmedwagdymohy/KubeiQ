"use client";

import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api";

const BUILT_IN = [
  { id: "viewer", name: "Viewer" },
  { id: "editor", name: "Editor" },
];

/** The roles a project member can have. Admins only. */
export function useRoles() {
  const roles = useQuery({ queryKey: ["roles"], queryFn: api.roles });
  const all = roles.data?.roles ?? BUILT_IN;
  return {
    ...roles,
    nameOf: (id: string) => all.find((r) => r.id === id)?.name ?? (roles.data ? "Removed role" : ""),
    /** For a picker: without a license for custom roles, only the one someone has already. */
    options: (current?: string) => {
      const usable = all.filter((r) => ["viewer", "editor", current].includes(r.id) || roles.data?.can_manage);
      const gone = current && current !== "admin" && !all.some((r) => r.id === current);
      return gone ? [...usable, { id: current, name: roles.data ? "Removed role" : "Loading" }] : usable;
    },
  };
}
