"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { api, type Preferences } from "@/lib/api";

const KEY = ["preferences"];

/** Preferences being saved, each with the value to send next if it changed again meanwhile. */
const saving = new Map<string, { next?: { value: unknown } }>();

/** One request at a time per preference, so quick changes in a row end with the last one saved. */
async function save(key: string, value: unknown) {
  const running = saving.get(key);
  if (running) {
    running.next = { value };
    return;
  }
  const state: { next?: { value: unknown } } = { next: { value } };
  saving.set(key, state);
  while (state.next) {
    const { value: latest } = state.next;
    state.next = undefined;
    await api.savePreference(key, latest).catch(() => undefined);
  }
  saving.delete(key);
}

/** All of the signed-in user's preferences, saved on the server (pinned items, sidebar, ...). */
export function usePreferences() {
  return useQuery({ queryKey: KEY, queryFn: api.preferences, staleTime: Infinity, retry: false });
}

/**
 * One preference with a setter. The value changes at once; saving happens in the background,
 * so a slow or failed save never blocks the UI (the next load shows what the server kept).
 */
export function usePreference<T>(key: string, fallback: T): [T, (value: T) => void, boolean] {
  const queryClient = useQueryClient();
  const prefs = usePreferences();
  const value = (prefs.data?.[key] as T | undefined) ?? fallback;
  const set = useCallback(
    (next: T) => {
      queryClient.setQueryData<Preferences>(KEY, (old) => ({ ...old, [key]: next }));
      void save(key, next);
    },
    [key, queryClient],
  );
  return [value, set, prefs.isSuccess];
}
