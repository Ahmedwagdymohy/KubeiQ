import type { ReactNode } from "react";

import { isRef, managerHref, REF_IN_TEXT } from "@/components/doctor/resource-links";
import { ProductLink } from "@/components/shared/product-link";
import { CodeBlock, RichText, Terminal } from "@/components/ui";
import { useProducts } from "@/hooks/use-products";

type Block =
  | { kind: "p" | "ul" | "ol"; lines: string[] }
  | { kind: "commands"; lines: string[] }
  | { kind: "code"; text: string };

const BULLET = /^\s*[-*•]\s+/;
const NUMBERED = /^\s*\d+[.)]\s+/;
const SHELL = new Set(["sh", "bash", "shell", "console", "zsh"]);
const COMMAND = /^(\$\s*)?(kubectl|helm|kustomize|curl|docker)\b/;

/** Splits an answer into paragraphs, lists and fenced code, the only formatting we ask for. */
function parse(text: string): Block[] {
  const blocks: Block[] = [];
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const fence = line.match(/^\s*```\s*([\w-]*)/);
    if (fence) {
      const body: string[] = [];
      while (++i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i]);
      const filled = body.filter((l) => l.trim());
      if (!filled.length) continue;
      const commands = SHELL.has(fence[1].toLowerCase()) || filled.every((l) => COMMAND.test(l.trim()));
      blocks.push(
        commands
          ? { kind: "commands", lines: filled.map((l) => l.trim().replace(/^\$\s*/, "")) }
          : { kind: "code", text: body.join("\n").trimEnd() },
      );
      continue;
    }
    if (!line.trim()) continue;
    const kind = BULLET.test(line) ? "ul" : NUMBERED.test(line) ? "ol" : "p";
    const content = line.replace(kind === "ul" ? BULLET : kind === "ol" ? NUMBERED : /^\s*#*\s*/, "");
    const last = blocks.at(-1);
    const blankBefore = i > 0 && !lines[i - 1].trim();
    if (last && last.kind === kind && (kind !== "p" || !blankBefore)) {
      if (kind === "p") last.lines[last.lines.length - 1] += ` ${content.trim()}`;
      else last.lines.push(content);
    } else {
      blocks.push({ kind, lines: [content.trim()] });
    }
  }
  return blocks;
}

/** Where links in an answer may go, and what happens when one is followed. */
type Links = { cluster?: string | null; onNavigate?: () => void };

const LINK = "font-medium text-accent underline-offset-2 hover:underline";
const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]\n]+\]\([^)\s]+\))/g;
const MARKDOWN_LINK = /^\[([^\]\n]+)\]\(([^)\s]+)\)$/;

const HERE = "http://kubeiq.invalid"; // any origin: only whether a path leaves it matters

/**
 * Model text is untrusted: only a path inside the app or an http(s) address becomes a link.
 * Anything else (`javascript:`, `data:`, protocol-relative) stays plain text.
 */
function safeHref(href: string): { href: string; external: boolean } | null {
  // Browsers drop tabs and line breaks from an address and read "\" as "/", so "/\t/evil.example"
  // and "/\evil.example" would leave the app. Neither belongs in a link: such text is not one.
  if (/[\u0000-\u0020\u007f\\]/.test(href)) return null;
  if (href.startsWith("/")) {
    if (href.startsWith("//")) return null;
    try {
      // Read it as the browser will: it must stay on the origin it is read against.
      if (new URL(href, HERE).origin !== HERE) return null;
    } catch {
      return null;
    }
    return { href, external: false };
  }
  try {
    const url = new URL(href);
    if (url.protocol === "https:" || url.protocol === "http:") return { href: url.toString(), external: true };
  } catch {
    // not an address
  }
  return null;
}

function Anchor({ href, links, children }: { href: string; links: Links; children: ReactNode }) {
  const target = safeHref(href);
  if (!target) return <>{children}</>;
  return target.external ? (
    <a href={target.href} target="_blank" rel="noopener noreferrer" className={LINK}>
      {children}
    </a>
  ) : (
    <ProductLink href={target.href} plain="" onClick={links.onNavigate} className={LINK}>
      {children}
    </ProductLink>
  );
}

/** A resource ref ("Deployment/shop/checkout") that opens the object in Cluster Manager. */
function Ref({ text, links, code = false }: { text: string; links: Links; code?: boolean }) {
  const href = useProducts().to(links.cluster ? managerHref(links.cluster, text) : null);
  const label = code ? <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[0.85em]">{text}</code> : <span className="font-mono text-[0.9em]">{text}</span>;
  if (!href) return code ? <RichText text={`\`${text}\``} /> : <>{text}</>;
  return (
    <ProductLink href={href} onClick={links.onNavigate} title="Open in Cluster Manager" className="text-accent underline-offset-2 hover:underline">
      {label}
    </ProductLink>
  );
}

/** Plain text, with any resource refs in it turned into links. */
function Plain({ text, links }: { text: string; links: Links }) {
  if (!links.cluster) return <>{text}</>;
  return <>{text.split(REF_IN_TEXT).map((part, i) => (i % 2 ? <Ref key={i} text={part} links={links} /> : part))}</>;
}

/** Inline formatting: **bold**, `code`, [links](/path) and resource refs. */
function Inline({ text, links }: { text: string; links: Links }) {
  return (
    <>
      {text.split(INLINE).map((part, i) => {
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
          return (
            <strong key={i} className="font-semibold text-fg">
              <Plain text={part.slice(2, -2)} links={links} />
            </strong>
          );
        }
        if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
          const code = part.slice(1, -1);
          return isRef(code) ? <Ref key={i} text={code} links={links} code /> : <RichText key={i} text={part} />;
        }
        const link = part.match(MARKDOWN_LINK);
        if (link) {
          return (
            <Anchor key={i} href={link[2]} links={links}>
              {link[1]}
            </Anchor>
          );
        }
        return <Plain key={i} text={part} links={links} />;
      })}
    </>
  );
}

/**
 * An answer from the model. With `cluster`, resource refs in it link to that cluster's objects in
 * Cluster Manager; `onNavigate` runs when a link inside the app is followed (to close a panel).
 */
export function AnswerText({ text, cluster = null, onNavigate }: { text: string } & Links) {
  const links: Links = { cluster, onNavigate };
  return (
    <div className="flex flex-col gap-3">
      {parse(text).map((block, i) => {
        switch (block.kind) {
          case "commands":
            return <Terminal key={i} commands={block.lines} />;
          case "code":
            return <CodeBlock key={i} text={block.text} />;
          case "ul":
          case "ol": {
            const List = block.kind;
            return (
              <List
                key={i}
                className={`flex flex-col gap-1 pl-5 ${block.kind === "ul" ? "list-disc" : "list-decimal"}`}
              >
                {block.lines.map((line, j) => (
                  <li key={j}>
                    <Inline text={line} links={links} />
                  </li>
                ))}
              </List>
            );
          }
          default:
            return (
              <p key={i}>
                <Inline text={block.lines[0]} links={links} />
              </p>
            );
        }
      })}
    </div>
  );
}
