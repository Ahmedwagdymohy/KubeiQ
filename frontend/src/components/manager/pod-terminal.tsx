"use client";

import "@xterm/xterm/css/xterm.css";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { control, input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { useProductionConfirm } from "@/hooks/use-production-confirm";
import { api, terminalUrl } from "@/lib/api";

const FONT_MIN = 10;
const FONT_MAX = 20;

/** The parts of an open terminal that the controls reach: text size changes without a reconnect. */
type Live = { setFontSize: (size: number) => void };

type State = "idle" | "connecting" | "open" | "closed";

/** The pod's containers (from its spec), for the terminal and file pickers. */
export function usePodContainers(cluster: string, namespace: string, pod: string) {
  const obj = useQuery({
    queryKey: ["manager", "object", cluster, { group: "", version: "v1", resource: "pods", namespace, name: pod }],
    queryFn: () => api.object(cluster, { group: "", version: "v1", resource: "pods", namespace, name: pod }),
  });
  const spec = obj.data?.object.spec as { containers?: { name: string }[] } | undefined;
  return (spec?.containers ?? []).map((c) => c.name);
}

/**
 * A shell in a container (ADR 0009). Opens on request, because every session is recorded:
 * bash, else ash, else sh. Distroless images get the kubectl debug command instead.
 *
 * A production cluster asks for its name once per browser session, shared with the Files tab.
 * Changing the text size keeps the session: the terminal is re-fitted and the shell is told its
 * new size.
 */
export function PodTerminal({ cluster, namespace, pod }: { cluster: string; namespace: string; pod: string }) {
  const containers = usePodContainers(cluster, namespace, pod);
  const [container, setContainer] = useState<string | null>(null);
  const [state, setState] = useState<State>("idle");
  const [error, setError] = useState<string | null>(null);
  const [fontSize, setFontSize] = useState(13);
  const [session, setSession] = useState(0);
  const [typed, setTyped] = useState("");
  const production = useProductionConfirm(cluster);
  const mustType = production.name !== null && !production.confirmed;
  const chosen = container ?? containers[0] ?? null;
  const host = useRef<HTMLDivElement>(null);
  const live = useRef<Live | null>(null);

  useEffect(() => {
    if (!session || !chosen || !host.current) return;
    let disposed = false;
    let socket: WebSocket | null = null;
    let cleanup = () => undefined as void;
    (async () => {
      const [{ Terminal }, { FitAddon }] = await Promise.all([import("@xterm/xterm"), import("@xterm/addon-fit")]);
      if (disposed || !host.current) return;
      const term = new Terminal({
        fontSize,
        fontFamily: "var(--font-jetbrains-mono), ui-monospace, monospace",
        cursorBlink: true,
        // xterm needs colour values: take them from the design tokens.
        theme: (() => {
          const css = getComputedStyle(document.documentElement);
          const token = (name: string) => css.getPropertyValue(name).trim();
          return { background: token("--terminal"), foreground: token("--terminal-text"), cursor: token("--accent") };
        })(),
      });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(host.current);
      fit.fit();
      setState("connecting");
      // The name typed just now, or the one remembered from earlier in this session.
      const confirm = production.name ? (production.confirm ?? typed.trim()) : undefined;
      socket = new WebSocket(terminalUrl(cluster, namespace, pod, chosen, confirm));
      const send = (msg: object) => socket?.readyState === WebSocket.OPEN && socket.send(JSON.stringify(msg));
      socket.onopen = () => {
        setState("open");
        send({ type: "resize", cols: term.cols, rows: term.rows });
        term.focus();
      };
      socket.onmessage = (event) => {
        const msg = JSON.parse(event.data as string) as { type: string; data?: string; message?: string };
        if (msg.type === "output" && msg.data) term.write(msg.data);
        else if (msg.type === "error") setError(msg.message ?? "The terminal could not start");
        else if (msg.type === "exit") setState("closed");
      };
      socket.onclose = () => setState("closed");
      const input = term.onData((data) => send({ type: "input", data }));
      const resize = new ResizeObserver(() => {
        fit.fit();
        send({ type: "resize", cols: term.cols, rows: term.rows });
      });
      resize.observe(host.current);
      live.current = {
        setFontSize: (size) => {
          term.options.fontSize = size;
          fit.fit();
          send({ type: "resize", cols: term.cols, rows: term.rows });
        },
      };
      cleanup = () => {
        live.current = null;
        resize.disconnect();
        input.dispose();
        socket?.close();
        term.dispose();
      };
    })();
    return () => {
      disposed = true;
      cleanup();
    };
    // The session restarts only when asked (Open, Reconnect); the text size is applied below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session]);

  const resizeText = (by: number) => {
    const next = Math.min(FONT_MAX, Math.max(FONT_MIN, fontSize + by));
    setFontSize(next);
    live.current?.setFontSize(next);
  };
  const open = () => {
    if (mustType) production.remember(typed.trim());
    setError(null);
    setSession((n) => n + 1);
  };

  return (
    <div className="flex flex-col gap-3 p-6">
      <div className="flex flex-wrap items-center gap-2">
        {containers.length > 1 && (
          <select aria-label="Container" value={chosen ?? ""} onChange={(e) => setContainer(e.target.value)} className={control} disabled={state === "open"}>
            {containers.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        )}
        {state === "idle" ? (
          <button
            type="button"
            className={primaryButton}
            disabled={!chosen || production.loading || (mustType && typed.trim() !== production.name)}
            onClick={open}
          >
            Open Terminal
          </button>
        ) : (
          <button type="button" className={secondaryButton} onClick={open}>
            Reconnect
          </button>
        )}
        <span className="text-sm text-subtle">{state === "connecting" ? "Connecting" : state === "open" ? "Connected" : state === "closed" ? "Session ended" : ""}</span>
        <div className="ml-auto flex items-center gap-1">
          <button type="button" aria-label="Smaller text" className={secondaryButton} disabled={fontSize <= FONT_MIN} onClick={() => resizeText(-1)}>
            A−
          </button>
          <button type="button" aria-label="Larger text" className={secondaryButton} disabled={fontSize >= FONT_MAX} onClick={() => resizeText(1)}>
            A+
          </button>
        </div>
      </div>
      {mustType && state === "idle" && (
        <label className="flex flex-col gap-1.5 rounded-lg bg-danger-soft p-3 text-sm">
          <span>
            This is a production cluster. Type <span className="font-mono">{production.name}</span> to open a terminal
          </span>
          <input className={input} value={typed} onChange={(e) => setTyped(e.target.value)} aria-label="Cluster name" autoComplete="off" spellCheck={false} />
        </label>
      )}
      {error && <p className="break-words rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">{error}</p>}
      <div className={`h-[60vh] overflow-hidden rounded-lg bg-terminal p-2 ${session ? "" : "hidden"}`}>
        <div ref={host} className="h-full w-full" />
      </div>
      {!session && (
        <p className="text-[13px] text-subtle">
          Every session is recorded in the activity log. Commands run with the container&apos;s own user
        </p>
      )}
    </div>
  );
}
