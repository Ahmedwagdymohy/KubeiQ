"use client";

import { useSyncExternalStore } from "react";

const never = () => () => undefined;

/**
 * True on Apple keyboards, where shortcuts read "⌘K" and "⌥1". False on the server and during
 * hydration, so the markup matches; the hint switches right after.
 */
export function useIsMac(): boolean {
  return useSyncExternalStore(
    never,
    () => /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent),
    () => false,
  );
}

/** How the palette shortcut is written on this keyboard. */
export const paletteHint = (mac: boolean) => (mac ? "⌘K" : "Ctrl K");

/** How the "switch to cluster n" shortcut is written on this keyboard. */
export const clusterHint = (mac: boolean, n: number) => (mac ? `⌥${n}` : `Alt ${n}`);
