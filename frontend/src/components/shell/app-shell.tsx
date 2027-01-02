"use client";

import { useQuery } from "@tanstack/react-query";
import Image from "next/image";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState, type ReactNode } from "react";

import { UserMenu } from "@/components/auth/user-menu";
import { ChevronIcon, CloseIcon, DocsIcon, MenuIcon, SearchIcon } from "@/components/icons";
import { DEFAULT_KIND } from "@/components/manager/kinds";
import { AssistantPanel } from "@/components/assistant/assistant-panel";
import { Dialog } from "@/components/dialog";
import { CommandPalette, openPalette } from "@/components/shell/command-palette";
import { ProductGate } from "@/components/shell/product-gate";
import { paletteHint, useIsMac } from "@/components/shell/shortcuts";
import { Sidebar } from "@/components/shell/sidebar";
import { StatusBar, useScopedClusters } from "@/components/shell/status-bar";
import { ThemeToggle } from "@/components/theme-toggle";
import { useToast } from "@/components/toast";
import { useHydrated } from "@/hooks/use-hydrated";
import { goToHash, useHash } from "@/hooks/use-hash";
import { useMe } from "@/hooks/use-me";
import { usePreference, usePreferences } from "@/hooks/use-preferences";
import { useProducts } from "@/hooks/use-products";
import { api } from "@/lib/api";
import { findResource, GITOPS_APPS, HELM_RELEASES, NAMESPACE_OVERVIEW, ROLLOUTS } from "@/lib/navigation";
import { GITHUB_URL, INSIGHTS, PRODUCTS } from "@/lib/products";
import { restoreClusterScope, setClusterScope, useClusterScope, resolveCluster } from "@/lib/scope";
import { areaFromHash, SETTINGS_AREAS } from "@/lib/settings-nav";

type Location = { kind: string | null; name: string | null; namespace: string | null; cluster: string | null; scope: string | null };
const NOWHERE: Location = { kind: null, name: null, namespace: null, cluster: null, scope: null };

/** Reads the URL query (which needs a Suspense boundary) and hands the parts the shell uses up. */
function LocationWatcher({ onChange }: { onChange: (l: Location) => void }) {
  const params = useSearchParams();
  const kind = params.get("kind");
  const name = params.get("name");
  const namespace = params.get("in");
  const cluster = params.get("cluster");
  const scope = params.get("namespace");
  useEffect(() => onChange({ kind, name, namespace, cluster, scope }), [kind, name, namespace, cluster, scope, onChange]);
  return null;
}

/**
 * The app frame: a teal top bar across the window, the grey menu under it, and the page beside the
 * menu with a breadcrumb row on top. On a phone the top bar stays and its menu button opens the
 * navigation as a sheet.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const hydrated = useHydrated();
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);
  const [location, setLocation] = useState<Location>(NOWHERE);
  const [sidebar, setSidebar] = usePreference<{ collapsed: boolean }>("sidebar", { collapsed: false });
  const toggleSidebar = useCallback(() => setSidebar({ collapsed: !sidebar.collapsed }), [sidebar, setSidebar]);
  const manager = useProducts().has("manager");
  const kind = pathname === "/manager" && manager ? (location.kind ?? DEFAULT_KIND) : null;
  // Close the phone menu whenever the page changes (adjusting state during render).
  const [lastPath, setLastPath] = useState(pathname);
  if (pathname !== lastPath) {
    setLastPath(pathname);
    setMenuOpen(false);
  }

  const prefs = usePreferences();
  useEffect(() => {
    if (!prefs.data) return;
    restoreClusterScope(prefs.data.cluster);
    const mono = (prefs.data.appearance as { mono?: string } | undefined)?.mono;
    if (mono === "system") document.documentElement.dataset.mono = "system";
    else delete document.documentElement.dataset.mono;
  }, [prefs.data]);

  // The phone menu belongs to narrow screens: close it when the window grows into the sidebar.
  useEffect(() => {
    if (!menuOpen) return;
    const wide = window.matchMedia("(min-width: 1024px)");
    const close = () => wide.matches && setMenuOpen(false);
    wide.addEventListener("change", close);
    return () => wide.removeEventListener("change", close);
  }, [menuOpen]);

  useClusterShortcuts();

  return (
    <div className="flex h-dvh flex-col bg-bg">
      <Suspense>
        <LocationWatcher onChange={setLocation} />
      </Suspense>
      <TopBar onMenu={() => setMenuOpen(true)} />
      <div className="flex min-h-0 flex-1">
        <aside className={`hidden shrink-0 bg-frame lg:flex lg:min-h-0 lg:flex-col ${sidebar.collapsed ? "w-12" : "w-60"}`}>
          <Sidebar pathname={pathname} kind={kind} collapsed={sidebar.collapsed} onToggle={toggleSidebar} />
        </aside>
        <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-bg">
          <div className="flex h-10 shrink-0 items-center gap-6 border-b border-border px-4 sm:px-6">
            <nav aria-label="Breadcrumb" className="min-w-0 text-[13px]">
              <Breadcrumb pathname={pathname} location={location} kind={kind} />
            </nav>
            {/* The status is about one cluster: not on Settings, and not on Fleet, which is about all. */}
            {!aboutAll(pathname) && <StatusBar />}
          </div>
          <div id="sheet" className="flex min-h-0 flex-1 flex-col overflow-auto">
            {/* A page's code can arrive after the shell's requests are answered: rendering it only in
                the browser keeps data on its first render from clashing with the server's HTML. */}
            {hydrated && <ProductGate pathname={pathname}>{children}</ProductGate>}
          </div>
        </main>
      </div>

      {menuOpen && (
        <Dialog label="Navigation" placement="right" onClose={() => setMenuOpen(false)} initialFocus="[data-close]" className="flex w-full flex-col bg-frame">
          <div className="flex h-12 shrink-0 items-center justify-between bg-bar px-4">
            <Brand />
            <button
              type="button"
              data-close
              aria-label="Close menu"
              onClick={() => setMenuOpen(false)}
              className="on-bar -mr-3 flex h-11 w-11 items-center justify-center rounded-lg text-muted transition-colors hover:bg-frame-hover hover:text-fg"
            >
              <CloseIcon width={18} height={18} />
            </button>
          </div>
          <Sidebar pathname={pathname} kind={kind} phone onNavigate={() => setMenuOpen(false)} />
        </Dialog>
      )}

      <CommandPalette onToggleSidebar={toggleSidebar} />
    </div>
  );
}

/**
 * Alt+1 to Alt+9 switch to the clusters in the switcher's order, with a short confirmation.
 * (Ctrl+number belongs to the browser's tabs.) Typing in a field is left alone.
 */
function useClusterShortcuts() {
  const { ordered } = useScopedClusters();
  const toast = useToast();
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      // `code`, not `key`: Option+1 types "¡" on a Mac.
      const digit = /^Digit([1-9])$/.exec(event.code)?.[1];
      if (!digit || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const el = event.target as HTMLElement | null;
      if (el?.isContentEditable || (el && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName))) return;
      const target = ordered[Number(digit) - 1];
      if (!target) return;
      event.preventDefault();
      setClusterScope(target.id);
      toast(`Switched to ${target.name}`);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [ordered, toast]);
}

function Brand() {
  return (
    <Link href="/" className="on-bar flex items-center gap-2 rounded-md text-base font-semibold text-fg">
      <Image src="/logo.png" alt="" width={26} height={26} priority />
      KubeiQ
    </Link>
  );
}

/** Pages about the whole install, not the cluster in scope. */
const aboutAll = (pathname: string) => pathname.startsWith("/settings") || pathname.startsWith("/fleet");

function pageName(pathname: string): string {
  if (pathname === "/") return "Overview";
  if (pathname.startsWith("/settings")) return "Settings";
  const page = [...PRODUCTS, ...INSIGHTS].find((p) => pathname === p.href || pathname.startsWith(`${p.href}/`));
  return page?.label ?? page?.name ?? "KubeiQ";
}

/** A breadcrumb part. `hash` marks a Settings area ("" is the page itself). */
type Crumb = { label: string; href: string; hash?: string };

/** "Home > cluster > page > object", each part a link. Narrow screens show where you are and nothing before it. */
function Breadcrumb({ pathname, location, kind }: { pathname: string; location: Location; kind: string | null }) {
  const hash = useHash();
  const me = useMe();
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const cluster = resolveCluster(clusters.data, useClusterScope());
  const kinds = useQuery({
    queryKey: ["manager", "kinds", cluster],
    queryFn: () => api.kinds(cluster!),
    enabled: Boolean(cluster) && kind !== null,
    staleTime: 5 * 60_000,
  });
  const title = pageName(pathname);
  const home = pathname === "/" ? "/" : `/${pathname.split("/")[1]}`;
  const parts: Crumb[] = [{ label: title, href: home }];
  let leaf: { name: string; sub: string | null } | null = null;

  if (pathname.startsWith("/settings")) {
    const area = areaFromHash(hash, me.data?.role === "admin");
    // Settings opens on its first area, so the page link clears the hash.
    parts[0].hash = "";
    parts.push({ label: SETTINGS_AREAS.find((a) => a.id === area)?.label ?? "", href: `/settings#${area}`, hash: area });
  } else if (kind) {
    const [g, , r] = kind.split("/");
    const served = kinds.data?.flatMap((c) => c.kinds).find((k) => (k.group || "core") === g && k.resource === r);
    // Keep the cluster and namespace the page is on; drop only the open object.
    const scope = new URLSearchParams();
    if (location.cluster) scope.set("cluster", location.cluster);
    if (location.scope) scope.set("namespace", location.scope);
    const query = scope.toString();
    parts[0].href = query ? `/manager?${query}` : "/manager";
    scope.set("kind", kind);
    const tabs = findResource(kind)?.group.tabs;
    parts[0].label = tabs?.title ?? "All Resources";
    parts[0].href += `${query ? "&" : "?"}kind=${tabs?.home ?? NAMESPACE_OVERVIEW}`;
    const page = { [NAMESPACE_OVERVIEW]: "Namespace Overview", [HELM_RELEASES]: "Helm Releases", [GITOPS_APPS]: "GitOps", [ROLLOUTS]: "Rollouts" }[kind];
    parts.push({ label: page ?? (findResource(kind)?.item.label ?? served?.label ?? r ?? kind), href: `/manager?${scope.toString()}` });
    if (location.name) leaf = { name: kind === GITOPS_APPS ? (location.name.split(":").at(-1) ?? location.name) : location.name, sub: location.namespace };
  }

  // Two parts of the same name ("Services / Services") read as a mistake.
  if (parts.length === 2 && parts[0].label === parts[1].label) parts.shift();
  const scoped = clusters.data?.find((c) => c.id === cluster);
  if (scoped && !aboutAll(pathname)) parts.unshift({ label: scoped.name, href: "/" });
  parts.unshift({ label: "Home", href: "/" });

  return (
    <ol className="flex min-w-0 items-center gap-1.5">
      {parts.map((part, i) => {
        const last = i === parts.length - 1 && !leaf;
        return (
          <li key={`${i}:${part.href}`} className={`min-w-0 items-center gap-1.5 ${last ? "flex" : "hidden sm:flex"}`}>
            {i > 0 && (
              // Narrow screens show only the last part, so the separator before it goes too.
              <ChevronIcon width={12} height={12} className="hidden shrink-0 text-subtle sm:block" />
            )}
            <Link
              href={part.href}
              aria-current={last ? "page" : undefined}
              onClick={(event) => {
                // Settings areas live in the hash, which a same-page link does not announce.
                if (part.hash === undefined || pathname !== "/settings") return;
                event.preventDefault();
                goToHash(part.hash);
              }}
              className={`truncate rounded underline-offset-2 hover:underline ${last ? "font-medium text-fg" : "text-muted hover:text-fg"}`}
            >
              {part.label}
            </Link>
          </li>
        );
      })}
      {leaf && (
        <li key="leaf" className="flex min-w-0 items-center gap-1.5">
          <ChevronIcon width={12} height={12} className="hidden shrink-0 text-subtle sm:block" />
          <span aria-current="page" className="truncate font-medium text-fg">
            {leaf.name}
          </span>
          {leaf.sub && <span className="hidden shrink-0 text-xs text-subtle md:inline">in {leaf.sub}</span>}
        </li>
      )}
    </ol>
  );
}

const barLink = "on-bar flex h-9 w-9 items-center justify-center rounded-lg text-muted transition-colors hover:bg-frame-hover hover:text-fg";

function TopBar({ onMenu }: { onMenu: () => void }) {
  const hint = paletteHint(useIsMac());
  return (
    <header className="flex h-12 shrink-0 items-center gap-2 bg-bar px-2 sm:gap-4 lg:px-4">
      <div className="flex items-center gap-1">
        <button
          type="button"
          aria-label="Open menu"
          onClick={onMenu}
          className="on-bar flex h-11 w-11 items-center justify-center rounded-lg text-muted transition-colors hover:bg-frame-hover hover:text-fg lg:hidden"
        >
          <MenuIcon width={18} height={18} />
        </button>
        <Brand />
      </div>
      <button
        type="button"
        onClick={openPalette}
        aria-label={`Search (${hint})`}
        className="on-bar ml-auto flex h-9 w-9 items-center justify-center gap-2 rounded-lg text-sm text-muted transition-colors hover:bg-white/20 hover:text-fg md:ml-0 md:h-8 md:w-full md:max-w-[420px] md:justify-start md:bg-bar-field md:px-3 lg:ml-[104px]"
      >
        <SearchIcon width={15} height={15} className="shrink-0" />
        <span className="hidden truncate md:inline">Search resources and settings</span>
        <kbd className="ml-auto hidden rounded border border-white/40 px-1 font-sans text-[11px] md:inline">{hint}</kbd>
      </button>
      <div className="flex items-center gap-1 md:ml-auto">
        <AssistantPanel />
        <ThemeToggle />
        <a href={`${GITHUB_URL}/tree/main/docs/user`} aria-label="Docs" title="Docs" className={`${barLink} hidden sm:flex`}>
          <DocsIcon />
        </a>
        <span className="hidden lg:block">
          <UserMenu compact />
        </span>
      </div>
    </header>
  );
}
