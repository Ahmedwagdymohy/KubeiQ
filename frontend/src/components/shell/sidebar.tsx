"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { UserMenu } from "@/components/auth/user-menu";
import { ActivityIcon, OverviewIcon, PinIcon, SettingsIcon, SidebarIcon } from "@/components/icons";
import { KindIcon } from "@/components/manager/kind-icons";
import { useToast } from "@/components/toast";
import { useAccess } from "@/hooks/use-access";
import { ClusterSwitcher, useScopedClusters } from "@/components/shell/status-bar";
import { goToHash, useHash } from "@/hooks/use-hash";
import { useMe } from "@/hooks/use-me";
import { usePreference } from "@/hooks/use-preferences";
import { useProducts } from "@/hooks/use-products";
import type { ProductId } from "@/lib/api";
import { findResource, MAX_PINS, NAMESPACE_OVERVIEW, RESOURCE_GROUPS, resourceHref } from "@/lib/navigation";
import { INSIGHTS, PRODUCTS, type Page } from "@/lib/products";

export type Entry = {
  href: string;
  label: string;
  icon: ReactNode;
  /** A page of Cluster Manager: it is the current one while a kind of this group is open. */
  group?: string;
};

const page = (p: Page): Entry => ({ href: p.href, label: p.label ?? p.name, icon: <p.icon width={16} height={16} /> });
const product = (id: ProductId) => page(PRODUCTS.find((p) => p.id === id)!);
const insight = (href: string) => page(INSIGHTS.find((p) => p.href === href)!);
const KIND_PAGES: Entry[] = RESOURCE_GROUPS.flatMap(({ name, icon, tabs }) =>
  tabs ? [{ href: resourceHref(tabs.home), label: tabs.title, icon: <KindIcon resource={icon} width={16} height={16} />, group: name }] : [],
);

const OVERVIEW: Entry = { href: "/", label: "Overview", icon: <OverviewIcon width={16} height={16} /> };
const ACTIVITY: Entry = { href: "/settings#activity", label: "Activity", icon: <ActivityIcon width={16} height={16} /> };
const SETTINGS: Entry = { href: "/settings", label: "Settings", icon: <SettingsIcon width={16} height={16} /> };

/** The menu, grouped by what someone comes to do. */
const MENU: { title: string; items: Entry[] }[] = [
  { title: "Diagnose", items: [product("doctor"), insight("/timeline")] },
  {
    title: "Resources",
    items: [
      ...KIND_PAGES,
      product("map"),
      { ...product("manager"), href: resourceHref(NAMESPACE_OVERVIEW), label: "All Resources", group: "" },
    ],
  },
  { title: "Optimize", items: [product("security"), product("cost"), product("upgrades"), insight("/distribution")] },
  { title: "All Clusters", items: [insight("/fleet")] },
];
const EVERY_ENTRY = [OVERVIEW, ...MENU.flatMap((g) => g.items)];

/** The Cluster Manager menu item a kind belongs to; everything without its own is in All Resources. */
function groupOf(kind: string | null): string {
  const group = findResource(kind)?.group;
  return group?.tabs ? group.name : "";
}

function isActive(pathname: string, href: string) {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

export function entryFor(href: string): Entry | null {
  const entry = EVERY_ENTRY.find((e) => e.href === href);
  if (entry) return entry;
  // Pinned before the menu had All Resources.
  if (href === "/manager") return { ...EVERY_ENTRY.find((e) => e.group === "")!, href };
  const kind = new URLSearchParams(href.split("?")[1] ?? "").get("kind");
  if (!kind) return null;
  // Kinds pinned from Cluster Manager, custom resources too: named after their resource.
  const found = findResource(kind);
  const resource = kind.split("/")[2] ?? kind;
  const label = found?.item.label ?? resource.charAt(0).toUpperCase() + resource.slice(1);
  return { href, label, icon: <KindIcon resource={resource} width={16} height={16} /> };
}

/**
 * The app's menu for the cluster in scope: the cluster at the top, then pages grouped by task, and
 * Settings at the foot. Collapses to an icon rail; up to five items can be pinned to the top. Both
 * are saved per user.
 */
export function Sidebar({
  pathname,
  kind,
  collapsed = false,
  phone = false,
  onToggle,
  onNavigate,
}: {
  pathname: string;
  /** The Cluster Manager kind on screen, from the URL. */
  kind: string | null;
  collapsed?: boolean;
  /** In the phone menu, which has the account at its foot. */
  phone?: boolean;
  onToggle?: () => void;
  onNavigate?: () => void;
}) {
  const me = useMe();
  const admin = me.data?.role === "admin";
  const [pins, setPins] = usePreference<string[]>("pinned", []);
  const toast = useToast();
  const hash = useHash();
  const current = pathname === "/manager" ? findResource(kind) : null;
  // Activity is a Settings area with its own row: only one of the two is the current page.
  const onActivity = pathname === "/settings" && hash === "#activity";

  const togglePin = (href: string) => {
    if (pins.includes(href)) setPins(pins.filter((p) => p !== href));
    else if (pins.length >= MAX_PINS) toast.error(`Pin up to ${MAX_PINS} items. Unpin one first`);
    else setPins([...pins, href]);
  };
  const doctor = useAccess().somewhere("investigate");
  const { to } = useProducts();
  const { current: cluster, ordered } = useScopedClusters();
  // Pins of a product that is off stay saved, and come back with it.
  const here = (e: Entry) => to(e.href) !== null && (e.href !== "/doctor" || doctor);
  const pinned = pins.map(entryFor).filter((e): e is Entry => e !== null && here(e));
  const active = (e: Entry) => {
    if (e.group !== undefined) return pathname === "/manager" && groupOf(kind) === e.group;
    if (e === ACTIVITY) return onActivity;
    if (e === SETTINGS) return isActive(pathname, "/settings") && !(admin && onActivity);
    return isActive(pathname, e.href);
  };
  const pinActive = (e: Entry) => {
    if (e.group !== undefined) return active(e);
    const k = new URLSearchParams(e.href.split("?")[1] ?? "").get("kind");
    return k ? pathname === "/manager" && current !== null && current.item.kind === findResource(k)?.item.kind : isActive(pathname, e.href);
  };
  const top = [OVERVIEW, ...(admin ? [ACTIVITY] : [])];
  const groups = MENU.map((g) => ({ ...g, items: g.items.filter(here) })).filter((g) => g.items.length > 0);
  // Already in Settings: an area lives in the hash, which a same-page link does not announce.
  const onClick = (e: Entry) => (pathname !== "/settings" ? undefined : e === ACTIVITY ? () => goToHash("activity") : undefined);

  if (collapsed)
    return (
      <nav aria-label="Main" className="flex min-h-0 flex-1 flex-col border-r border-border">
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto py-2">
          {pinned.map((e) => (
            <RailLink key={`pin-${e.href}`} entry={e} active={pinActive(e)} />
          ))}
          {pinned.length > 0 && <hr className="mx-3 my-1.5 border-border" />}
          {top.map((e) => (
            <RailLink key={e.href} entry={e} active={active(e)} onClick={onClick(e)} />
          ))}
          {groups.map((g) => (
            <div key={g.title} role="group" aria-label={g.title} className="mt-1.5 flex flex-col border-t border-border pt-1.5">
              {g.items.map((e) => (
                <RailLink key={e.href} entry={e} active={active(e)} />
              ))}
            </div>
          ))}
        </div>
        <div className="flex flex-col border-t border-border py-1.5">
          <RailLink entry={SETTINGS} active={active(SETTINGS)} />
          <button
            type="button"
            onClick={onToggle}
            aria-label="Expand menu"
            title="Expand menu"
            className="flex h-9 items-center justify-center text-subtle outline-offset-[-2px] transition-colors hover:bg-frame-hover hover:text-fg"
          >
            <SidebarIcon />
          </button>
        </div>
      </nav>
    );

  const row = (e: Entry) => (
    <NavRow
      key={e.href}
      entry={e}
      active={active(e)}
      pinned={pins.includes(e.href)}
      onPin={e === OVERVIEW || e === ACTIVITY ? undefined : () => togglePin(e.href)}
      onClick={onClick(e)}
      onNavigate={onNavigate}
    />
  );
  return (
    <nav aria-label="Main" className="flex min-h-0 flex-1 flex-col lg:border-r lg:border-border">
      {cluster && (
        <div className="border-b border-border px-2 py-2">
          <ClusterSwitcher current={cluster} ordered={ordered} wide />
        </div>
      )}
      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto py-2.5">
        {pinned.length > 0 && (
          <Group title="Pinned">
            {pinned.map((e) => (
              <NavRow key={e.href} entry={e} active={pinActive(e)} pinned onPin={() => togglePin(e.href)} onNavigate={onNavigate} />
            ))}
          </Group>
        )}
        <div className="flex flex-col">{top.map(row)}</div>
        {groups.map((g) => (
          <Group key={g.title} title={g.title}>
            {g.items.map(row)}
          </Group>
        ))}
      </div>
      <div className="flex items-center border-t border-border py-1.5">
        <div className="min-w-0 flex-1">
          <NavRow entry={SETTINGS} active={active(SETTINGS)} onNavigate={onNavigate} />
        </div>
        {onToggle && (
          <button
            type="button"
            onClick={onToggle}
            aria-label="Collapse menu"
            title="Collapse menu"
            className="mx-2 flex h-8 w-8 shrink-0 items-center justify-center rounded text-subtle transition-colors hover:bg-frame-hover hover:text-fg"
          >
            <SidebarIcon />
          </button>
        )}
      </div>
      {phone && (
        <div className="border-t border-border p-2">
          <UserMenu onNavigate={onNavigate} />
        </div>
      )}
    </nav>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={title} className="flex flex-col">
      <p className="px-4 pb-1 text-xs font-medium text-subtle">{title}</p>
      {children}
    </div>
  );
}

function NavRow({
  entry,
  active,
  pinned = false,
  onPin,
  onClick,
  onNavigate,
}: {
  entry: Entry;
  active: boolean;
  pinned?: boolean;
  onPin?: () => void;
  /** Replaces the link's own navigation (same-page hash links). */
  onClick?: () => void;
  onNavigate?: () => void;
}) {
  return (
    <div className="group relative">
      <Link
        href={entry.href}
        onClick={(event) => {
          if (onClick) {
            event.preventDefault();
            onClick();
          }
          onNavigate?.();
        }}
        aria-current={active ? "page" : undefined}
        className={`flex h-10 items-center gap-3 border-l-[3px] pl-[13px] pr-8 text-sm outline-offset-[-2px] transition-colors lg:h-8 ${active ? "border-accent bg-frame-hover font-medium text-accent" : "border-transparent text-muted hover:bg-frame-hover hover:text-fg"}`}
      >
        <span className={active ? "text-accent" : "text-subtle"}>{entry.icon}</span>
        <span className="truncate">{entry.label}</span>
      </Link>
      {onPin && (
        <button
          type="button"
          onClick={onPin}
          aria-label={pinned ? `Unpin ${entry.label}` : `Pin ${entry.label}`}
          title={pinned ? "Unpin" : "Pin to the top"}
          // Shown on hover, on keyboard focus anywhere in the row, and always where there is no hover (touch).
          className={`absolute right-1.5 top-1/2 flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded-md opacity-0 transition-opacity hover:bg-bg focus-visible:opacity-100 group-focus-within:opacity-100 group-hover:opacity-100 [@media(hover:none)]:opacity-100 ${
            pinned ? "text-accent" : "text-subtle"
          }`}
        >
          <PinIcon width={13} height={13} />
        </button>
      )}
    </div>
  );
}

function RailLink({ entry, active, onClick }: { entry: Entry; active: boolean; onClick?: () => void }) {
  return (
    <Link
      href={entry.href}
      aria-label={entry.label}
      title={entry.label}
      onClick={(event) => {
        if (!onClick) return;
        event.preventDefault();
        onClick();
      }}
      aria-current={active ? "page" : undefined}
      className={`flex h-9 shrink-0 items-center justify-center border-l-[3px] pr-[3px] outline-offset-[-2px] transition-colors ${
        active ? "border-accent bg-frame-hover text-accent" : "border-transparent text-subtle hover:bg-frame-hover hover:text-fg"
      }`}
    >
      {entry.icon}
    </Link>
  );
}
