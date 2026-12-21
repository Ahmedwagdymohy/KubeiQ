"use client";

import { useSyncExternalStore } from "react";

const subscribe = () => () => undefined;

/**
 * False on the server and while the page hydrates, true afterwards.
 *
 * A screen that picks its first render from a query can differ from what the server sent: the
 * shell hydrates first and may have the answer cached before the screen hydrates. Render the
 * server's version (usually the skeleton) until this is true.
 */
export function useHydrated(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => true,
    () => false,
  );
}
