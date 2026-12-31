"use client";

import { useQuery } from "@tanstack/react-query";
import Image from "next/image";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState, type ReactNode } from "react";

import { CloseIcon, MenuIcon, SearchIcon } from "@/components/icons";
import { DEFAULT_KIND } from "@/components/manager/kinds";
import { AssistantPanel } from "@/components/assistant/assistant-panel";
import { Dialog } from "@/components/dialog";
import { CommandPalette, openPalette } from "@/components/shell/command-palette";
import { ProductGate } from "@/components/shell/product-gate";
import { paletteHint, useIsMac } from "@/components/shell/shortcuts";
import { Sidebar } from "@/components/shell/sidebar";
import { ClusterSwitcher, StatusBar, useScopedClusters } from "@/components/shell/status-bar";
import { ThemeToggle } from "@/components/theme-toggle";
import { useToast } from "@/components/toast";
import { useHydrated } from "@/hooks/use-hydrated";
import { goToHash, useHash } from "@/hooks/use-hash";
import { useMe } from "@/hooks/use-me";
import { usePreference, usePreferences } from "@/hooks/use-preferences";
import { useProducts } from "@/hooks/use-products";
import { api } from "@/lib/api";
import { findResource, GITOPS_APPS, HELM_RELEASES, NAMESPACE_OVERVIEW, ROLLOUTS } from "@/lib/navigation";
import { INSIGHTS, PRODUCTS } from "@/lib/products";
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
 * The app frame: a tinted sidebar and 48px top bar around a white sheet that holds the page, with
 * the cluster status bar at the top of the sheet. On a phone the frame folds into the top bar, and
 * the menu opens the navigation as a sheet.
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
    <div
      className={`flex h-dvh flex-col bg-frame lg:grid lg:grid-rows-[48px_minmax(0,1fr)] ${
        sidebar.collapsed ? "lg:grid-cols-[60px_minmax(0,1fr)]" : "lg:grid-cols-[228px_minmax(0,1fr)]"
      }`}
    >
      <Suspense>
        <LocationWatcher onChange={setLocation} />
      </Suspense>
      <aside className="hidden lg:row-span-2 lg:flex lg:min-h-0 lg:flex-col">
        <Sidebar pathname={pathname} kind={kind} collapsed={sidebar.collapsed} onToggle={toggleSidebar} />
      </aside>

      <TopBar pathname={pathname} location={location} kind={kind} onMenu={() => setMenuOpen(true)} />

      <main className="flex min-h-0 flex-1 flex-col overflow-hidden bg-bg lg:mb-2 lg:mr-2 lg:rounded-2xl lg:border lg:border-border">
        {/* The status bar is about one cluster: not on Settings, and not on Fleet, which is about all. */}
        {!pathname.startsWith("/settings") && !pathname.startsWith("/fleet") && <StatusBar />}
        <div id="sheet" className="flex min-h-0 flex-1 flex-col overflow-auto">
          {/* A page's code can arrive after the shell's requests are answered: rendering it only in
              the browser keeps data on its first render from clashing with the server's HTML. */}
          {hydrated && <ProductGate pathname={pathname}>{children}</ProductGate>}
        </div>
      </main>

      {menuOpen && (
        <Dialog label="Navigation" placement="right" onClose={() => setMenuOpen(false)} initialFocus="[data-close]" className="flex w-full flex-col bg-frame">
          <div className="flex h-12 shrink-0 items-center justify-between px-4">
            <Brand />
            <button
              type="button"
              data-close
              aria-label="Close menu"
              onClick={() => setMenuOpen(false)}
              className="flex h-11 w-11 items-center justify-center rounded-lg text-muted transition-colors hover:bg-frame-hover hover:text-fg"
            >
              <CloseIcon width={18} height={18} />
            </button>
          </div>
          <PhoneClusterPicker />
          <Sidebar pathname={pathname} kind={kind} hideBrand onNavigate={() => setMenuOpen(false)} />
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
    <Link href="/" className="flex items-center gap-2 rounded-md text-[15px] font-semibold tracking-tight">
      <Image src="/logo.png" alt="" width={26} height={26} priority />
      KubeiQ
    </Link>
  );
}

function PhoneClusterPicker() {
  const { current, ordered } = useScopedClusters();
  if (!current) return null;
  return (
    <div className="px-4 pb-3">
      <ClusterSwitcher current={current} ordered={ordered} wide />
    </div>
  );
}

function productName(pathname: string): string {
  if (pathname === "/") return "Overview";
  if (pathname.startsWith("/settings")) return "Settings";
  return [...PRODUCTS, ...INSIGHTS].find((p) => pathname === p.href || pathname.startsWith(`${p.href}/`))?.name ?? "KubeiQ";
}

/** A breadcrumb part. `hash` marks a Settings area ("" is the page itself). */
type Crumb = { label: string; href: string; hash?: string };

/** "Group / Page / Resource", each part a link: the middle collapses on narrow screens. */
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
  const title = productName(pathname);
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
    const page = { [NAMESPACE_OVERVIEW]: "Namespace Overview", [HELM_RELEASES]: "Helm Releases", [GITOPS_APPS]: "GitOps", [ROLLOUTS]: "Rollouts" }[kind];
    parts.push({ label: page ?? (findResource(kind)?.item.label ?? served?.label ?? r ?? kind), href: `/manager?${scope.toString()}` });
    if (location.name) leaf = { name: kind === GITOPS_APPS ? (location.name.split(":").at(-1) ?? location.name) : location.name, sub: location.namespace };
  }

  if (parts.length === 1 && !leaf)
    return pathname === "/" ? (
      <span className="font-medium text-fg">{title}</span>
    ) : (
      <h1 className="truncate text-[15px] font-semibold text-fg">{title}</h1>
    );

  return (
    <ol className="flex min-w-0 items-center gap-2">
      {parts.map((part, i) => {
        const last = i === parts.length - 1 && !leaf;
        const middle = i > 0 && !last;
        return (
          <li key={`${i}:${part.href}`} className={`flex min-w-0 items-center gap-2 ${middle || (!last && i === 0) ? "hidden sm:flex" : "flex"}`}>
            {i > 0 && (
              // Narrow screens show only the last part, so the separator before it goes too.
              <span aria-hidden="true" className="hidden text-subtle sm:inline">
                /
              </span>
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
        <li key="leaf" className="flex min-w-0 items-center gap-2">
          <span aria-hidden="true" className="text-subtle">
            /
          </span>
          <span aria-current="page" className="truncate font-mono text-[13px] font-medium text-fg">
            {leaf.name}
          </span>
          {leaf.sub && <span className="hidden shrink-0 text-xs text-subtle md:inline">in {leaf.sub}</span>}
        </li>
      )}
    </ol>
  );
}

function TopBar({
  pathname,
  location,
  kind,
  onMenu,
}: {
  pathname: string;
  location: Location;
  kind: string | null;
  onMenu: () => void;
}) {
  const hint = paletteHint(useIsMac());
  return (
    <header className="flex h-12 shrink-0 items-center gap-3 px-2 lg:pl-1 lg:pr-4">
      <button
        type="button"
        aria-label="Open menu"
        onClick={onMenu}
        className="flex h-11 w-11 items-center justify-center rounded-lg text-muted transition-colors hover:bg-frame-hover hover:text-fg lg:hidden"
      >
        <MenuIcon width={18} height={18} />
      </button>
      <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-2 text-sm">
        <Breadcrumb pathname={pathname} location={location} kind={kind} />
      </nav>
      <div className="ml-auto flex items-center gap-2">
        <button
          type="button"
          onClick={openPalette}
          aria-label={`Search (${hint})`}
          className="flex h-8 items-center gap-2 rounded-lg border border-control bg-bg px-2.5 text-sm text-subtle transition-colors hover:border-subtle hover:text-fg"
        >
          <SearchIcon width={14} height={14} />
          <span className="hidden md:inline">Search</span>
          <kbd className="hidden rounded border border-border px-1 font-sans text-[11px] md:inline">{hint}</kbd>
        </button>
        <AssistantPanel />
        <ThemeToggle />
      </div>
    </header>
  );
}
