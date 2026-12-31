"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { CheckIcon, CopyIcon } from "@/components/icons";
import { useToast } from "@/components/toast";
import { exactTime, timeAgo } from "@/lib/time";

const DOTS: Record<string, string> = {
  critical: "bg-danger",
  warning: "bg-warning",
  info: "bg-subtle",
  healthy: "bg-healthy",
};

const DOT_LABELS: Record<string, string> = {
  critical: "Critical",
  warning: "Warning",
  info: "Info",
  healthy: "Healthy",
};

/**
 * A status dot. Colour is never the only signal: screen readers get the word, and a critical
 * dot is a diamond and a warning a square, so the three read apart without colour.
 */
export function Dot({ tone, pulse = false, label }: { tone: string; pulse?: boolean; label?: string }) {
  const shape = tone === "critical" ? "rotate-45 rounded-[1px]" : tone === "warning" ? "rounded-[2px]" : "rounded-full";
  return (
    <span
      role="img"
      aria-label={label ?? DOT_LABELS[tone] ?? tone}
      className={`inline-block h-2 w-2 shrink-0 ${shape} ${DOTS[tone] ?? "bg-subtle"} ${pulse ? "animate-pulse" : ""}`}
    />
  );
}

/**
 * Beside the name of a feature that has not run on the real thing yet. `untried` says what is
 * missing in a few words and ends the sentence "Not yet tried ...": "with a real Slack workspace".
 * It must be true according to docs/user/verified-environments.md.
 */
export function Preview({ untried, className = "" }: { untried: string; className?: string }) {
  const text = `Not yet tried ${untried}`;
  return (
    <span
      title={text}
      className={`inline-block shrink-0 whitespace-nowrap rounded border border-control px-1.5 py-px align-middle text-[11px] font-medium leading-4 tracking-normal text-muted ${className}`}
    >
      Preview<span className="sr-only">. {text}</span>
    </span>
  );
}

/** `Preview` with its sentence written out, for the head of a page or section: a tooltip is no use on a phone. */
export function PreviewNote({ untried, className = "" }: { untried: string; className?: string }) {
  return (
    <p className={`text-[13px] text-subtle ${className}`}>
      <span className="mr-2 inline-block whitespace-nowrap rounded border border-control px-1.5 py-px text-[11px] font-medium leading-4 text-muted">Preview</span>
      Not yet tried {untried}
    </p>
  );
}

/** A relative time ("5m ago") whose tooltip and machine value are the exact time. */
export function TimeAgo({ value, className = "" }: { value: string | number | Date | null | undefined; className?: string }) {
  if (!value) return null;
  return (
    <time dateTime={new Date(value).toISOString()} title={exactTime(value)} className={className} suppressHydrationWarning>
      {timeAgo(value)}
    </time>
  );
}

/**
 * The title row of a page: the title, one plain line under it that states the finding, and the
 * page's actions on the right (one filled primary at most). The row wraps on narrow screens.
 */
export function PageHeader({ title, subline, children }: { title: string; subline?: ReactNode; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
      <div className="flex min-w-0 flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {subline && <p className="text-sm text-muted">{subline}</p>}
      </div>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

export type TabItem = { id: string; label: string; href: string };

/**
 * The views of a page as 2px underline tabs. Each is a link, so a view can be shared or opened in
 * a new tab. On a narrow screen the row scrolls, and the current tab is always in it.
 */
export function TabNav({ label, items, active }: { label: string; items: TabItem[]; active: string }) {
  const nav = useCurrentInView(active, items.length);
  return (
    <nav ref={nav} className="flex gap-1 overflow-x-auto border-b border-border" aria-label={label}>
      {items.map((item) => (
        <NavLink
          key={item.id}
          href={item.href}
          current={item.id === active}
          className={`shrink-0 border-b-2 px-2 py-2 text-sm sm:px-3 font-medium outline-offset-[-2px] transition-colors ${
            item.id === active ? "border-accent text-fg" : "border-transparent text-muted hover:text-fg"
          }`}
        >
          {item.label}
        </NavLink>
      ))}
    </nav>
  );
}

/** The sections inside one tab, one level under `TabNav`. */
export function SectionNav({ label, items, active }: { label: string; items: TabItem[]; active: string }) {
  const nav = useCurrentInView(active, items.length);
  return (
    <nav ref={nav} className="flex gap-1 overflow-x-auto" aria-label={label}>
      {items.map((item) => (
        <NavLink
          key={item.id}
          href={item.href}
          current={item.id === active}
          className={`flex h-8 shrink-0 items-center rounded-lg px-3 text-sm outline-offset-[-2px] transition-colors ${
            item.id === active ? "bg-surface-2 font-semibold text-fg" : "font-medium text-muted hover:bg-surface hover:text-fg"
          }`}
        >
          {item.label}
        </NavLink>
      ))}
    </nav>
  );
}

/** Scrolls the current item to the middle of a scrolling row, so its neighbours show on both sides. */
function useCurrentInView(active: string, count: number) {
  const nav = useRef<HTMLElement>(null);
  useEffect(() => {
    nav.current?.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [active, count]);
  return nav;
}

function NavLink({ href, current, className, children }: { href: string; current: boolean; className: string; children: ReactNode }) {
  const shared = { className, "aria-current": current ? ("page" as const) : undefined };
  // A view named by the hash needs the browser's own link: Next's does not announce the change.
  if (href.startsWith("#"))
    return (
      <a href={href} {...shared}>
        {children}
      </a>
    );
  return (
    <Link href={href} replace scroll={false} {...shared}>
      {children}
    </Link>
  );
}

const PILLS = {
  neutral: "bg-surface-2 text-muted",
  healthy: "bg-healthy/10 text-healthy",
  warning: "bg-warning-soft text-warning",
  danger: "bg-danger-soft text-danger",
  accent: "bg-accent/10 text-accent",
} as const;

/** A state as a word in a pill, inside a row or beside a value. The word carries the meaning. */
export function Pill({ tone = "neutral", title, children }: { tone?: keyof typeof PILLS; title?: string; children: ReactNode }) {
  return (
    <span title={title} className={`inline-flex h-5 max-w-full shrink-0 items-center truncate rounded-full px-2 text-xs font-medium ${PILLS[tone]}`}>
      {children}
    </span>
  );
}

export function SectionLabel({ children }: { children: ReactNode }) {
  return <p className="text-sm font-medium text-muted">{children}</p>;
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const toast = useToast();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      toast("Copied");
      setTimeout(() => setCopied(false), 1500);
    } catch {
      toast.error("Copying needs HTTPS or localhost. Select the text and copy it instead");
    }
  };
  return (
    <button
      type="button"
      onClick={copy}
      aria-label={copied ? "Copied" : "Copy command"}
      title={copied ? "Copied" : "Copy"}
      className="shrink-0 rounded p-1 text-terminal-fg/50 transition-colors hover:bg-white/10 hover:text-terminal-fg"
    >
      {copied ? <CheckIcon className="text-accent" /> : <CopyIcon />}
    </button>
  );
}

/** Values the user must fill in, such as `<database-url>`. */
const PLACEHOLDER = /(<[a-z][a-z0-9-]*>)/;

export function hasPlaceholder(command: string) {
  return PLACEHOLDER.test(command);
}

/** Terminal-style block: one runnable command per line, each with its own copy button. */
export function Terminal({ commands }: { commands: string[] }) {
  return (
    <div className="overflow-hidden rounded-lg bg-terminal">
      <ul className="flex flex-col py-2.5">
        {commands.map((command) => (
          <li key={command} className="flex items-start gap-3 px-4 py-1.5 hover:bg-white/[0.03]">
            <span className="select-none font-mono text-sm leading-6 text-accent">$</span>
            <code className="min-w-0 flex-1 whitespace-pre-wrap break-words font-mono text-sm leading-6 text-terminal-fg [font-variant-ligatures:none]">
              {command.split(PLACEHOLDER).map((part, i) =>
                i % 2 ? (
                  <span key={i} className="text-terminal-warn">
                    {part}
                  </span>
                ) : (
                  part
                ),
              )}
            </code>
            <CopyButton text={command} />
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Spinner() {
  return <span className="inline-block h-2 w-2 shrink-0 animate-pulse rounded-full bg-accent" />;
}

/** Renders `backtick` spans from AI text as inline code. */
export function RichText({ text }: { text: string }) {
  const parts = text.split(/(`[^`]+`)/g);
  return (
    <>
      {parts.map((part, i) =>
        part.startsWith("`") && part.endsWith("`") && part.length > 2 ? (
          <code key={i} className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[0.85em] text-fg">
            {part.slice(1, -1)}
          </code>
        ) : (
          part
        ),
      )}
    </>
  );
}

/** Read-only text such as YAML or logs, in the terminal palette, with one copy button. */
export function CodeBlock({ text, className = "" }: { text: string; className?: string }) {
  return (
    <div className="relative overflow-hidden rounded-lg bg-terminal">
      <div className="absolute right-2 top-2">
        <CopyButton text={text} />
      </div>
      <pre
        className={`overflow-auto p-4 pr-10 font-mono text-xs leading-5 text-terminal-fg ${className}`}
      >
        {text}
      </pre>
    </div>
  );
}
