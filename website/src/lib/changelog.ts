import { readFileSync } from "node:fs";
import path from "node:path";

import { GITHUB_URL } from "@/lib/site";

/** One piece of a line: plain text, **bold**, `code` or a [link](address). */
export type Span = { kind: "text" | "bold" | "code"; text: string } | { kind: "link"; text: string; href: string };
export type Block =
  | { kind: "heading"; text: string }
  | { kind: "paragraph"; spans: Span[] }
  | { kind: "list"; items: Span[][] };
export type Release = { version: string; date: string; blocks: Block[] };

const INLINE = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)/g;

/** Links inside the changelog point into the repository; on the site they must be whole addresses. */
function address(href: string): string {
  if (/^https?:\/\//.test(href)) return href;
  if (href.startsWith("#")) return `${GITHUB_URL}/blob/main/CHANGELOG.md${href}`;
  return `${GITHUB_URL}/blob/main/${href.replace(/^\.?\//, "")}`;
}

function inline(text: string): Span[] {
  const spans: Span[] = [];
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > last) spans.push({ kind: "text", text: text.slice(last, match.index) });
    if (match[1] !== undefined) spans.push({ kind: "bold", text: match[1] });
    else if (match[2] !== undefined) spans.push({ kind: "code", text: match[2] });
    else spans.push({ kind: "link", text: match[3], href: address(match[4]) });
    last = match.index + match[0].length;
  }
  if (last < text.length) spans.push({ kind: "text", text: text.slice(last) });
  return spans;
}

/** The blocks of one release: `###` headings, paragraphs and bullet lists (wrapped lines joined). */
function blocks(lines: string[]): Block[] {
  const out: Block[] = [];
  let paragraph: string[] = [];
  let items: string[] | null = null;
  const flush = () => {
    if (paragraph.length) out.push({ kind: "paragraph", spans: inline(paragraph.join(" ")) });
    if (items) out.push({ kind: "list", items: items.map(inline) });
    paragraph = [];
    items = null;
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
    if (line.startsWith("### ")) {
      flush();
      out.push({ kind: "heading", text: line.slice(4) });
    } else if (line.startsWith("- ")) {
      if (paragraph.length) flush();
      (items ??= []).push(line.slice(2));
    } else if (line.trim() === "") {
      flush();
    } else if (items) {
      items[items.length - 1] += ` ${line.trim()}`;
    } else {
      paragraph.push(line.trim());
    }
  }
  flush();
  return out;
}

/**
 * Every released version from the repository's CHANGELOG.md, newest first. Read when the site is
 * built, so the page can never say something the changelog does not. "Unreleased" is left out.
 */
export function releases(): Release[] {
  const text = readFileSync(path.join(process.cwd(), "..", "CHANGELOG.md"), "utf8");
  const out: Release[] = [];
  let current: { version: string; date: string; lines: string[] } | null = null;
  const close = () => {
    if (current) out.push({ version: current.version, date: current.date, blocks: blocks(current.lines) });
  };
  for (const line of text.split("\n")) {
    const head = /^## (\d+\.\d+\.\d+)\s+[—-]\s+(\d{4}-\d{2}-\d{2})\s*$/.exec(line);
    if (head) {
      close();
      current = { version: head[1], date: head[2], lines: [] };
    } else if (line.startsWith("## ")) {
      close();
      current = null;
    } else if (current) {
      current.lines.push(line);
    }
  }
  close();
  return out;
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** "2026-12-31" as "31 December 2026", without a time zone moving the day. */
export function longDate(iso: string): string {
  const [year, month, day] = iso.split("-").map(Number);
  return `${day} ${MONTHS[month - 1]} ${year}`;
}
