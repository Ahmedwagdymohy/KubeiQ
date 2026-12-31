"use client";

import { useEffect, useRef, type ReactNode } from "react";

import { AboutSection } from "@/components/settings/about-section";
import { AlertsSection } from "@/components/settings/alerts-section";
import { ChatBotSection } from "@/components/settings/chat-bot-section";
import { NotificationsSection } from "@/components/settings/notifications-section";
import { AppearanceSection, DangerSection, GeneralSection } from "@/components/settings/workspace-sections";
import { GitSection } from "@/components/settings/git-section";
import { LicenseSection } from "@/components/settings/license-section";
import { LogSourcesSection } from "@/components/settings/log-sources-section";
import { AccountSection } from "@/components/settings/account-section";
import { ActivitySection } from "@/components/settings/activity-section";
import { AISection } from "@/components/settings/ai-section";
import { ChangesSection } from "@/components/settings/changes-section";
import { ClustersSection } from "@/components/settings/clusters-section";
import { McpSourcesSection } from "@/components/settings/mcp-sources-section";
import { MemorySection } from "@/components/settings/memory-section";
import { ProjectsSection } from "@/components/settings/projects-section";
import { RegistriesSection } from "@/components/settings/registries-section";
import { RegistryLookupSection } from "@/components/settings/registry-lookup-section";
import { RunbooksSection } from "@/components/settings/runbooks-section";
import { RolesSection } from "@/components/settings/roles-section";
import { SharingSection } from "@/components/settings/sharing-section";
import { SignInSection } from "@/components/settings/signin-section";
import { SsoSection } from "@/components/settings/sso-section";
import { TokensSection } from "@/components/settings/tokens-section";
import { TwoFactorPolicySection } from "@/components/settings/two-factor-section";
import { UsersSection } from "@/components/settings/users-section";
import { control } from "@/components/settings/fields";
import { goToHash, useHash } from "@/hooks/use-hash";
import { useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import type { ProductId } from "@/lib/api";
import { areaFromHash, settingsAreas, type SettingsArea } from "@/lib/settings-nav";

const VIEWS: Record<SettingsArea, (has: (product: ProductId) => boolean) => ReactNode> = {
  general: () => <GeneralSection />,
  notifications: () => <NotificationsSection />,
  alerts: () => <AlertsSection />,
  chat: () => <ChatBotSection />,
  appearance: () => <AppearanceSection />,
  license: () => <LicenseSection />,
  danger: () => <DangerSection />,
  ai: () => <AISection />,
  "mcp-sources": (has) => (has("doctor") ? <McpSourcesSection /> : <p className="text-sm text-muted">MCP sources are used by Cluster Doctor, which is not turned on.</p>),
  clusters: () => <ClustersSection />,
  memory: () => <MemorySection />,
  runbooks: () => <RunbooksSection />,
  registries: (has) => (
    <>
      {has("security") && <RegistriesSection />}
      <RegistryLookupSection />
    </>
  ),
  changes: () => <ChangesSection />,
  git: () => <GitSection />,
  logs: () => <LogSourcesSection />,
  users: () => <UsersSection />,
  signin: () => (
    <>
      <SignInSection />
      <SsoSection />
      <TwoFactorPolicySection />
    </>
  ),
  projects: () => (
    <>
      <ProjectsSection />
      <RolesSection />
    </>
  ),
  activity: () => <ActivitySection />,
  account: () => <AccountSection />,
  tokens: () => <TokensSection />,
  sharing: () => <SharingSection />,
  about: () => <AboutSection />,
};

/** Settings: one view per area, chosen by the URL hash (/settings#ai, #clusters, ...). */
export function SettingsView() {
  const me = useMe();
  const { has } = useProducts();
  const hash = useHash();
  const admin = me.data?.role === "admin";
  const areas = settingsAreas(admin);
  const active = areaFromHash(hash, admin);

  const groups = [...new Set(areas.map((a) => a.group))];
  const nav = useRef<HTMLElement>(null);
  // The list is longer than a small window: the current area has to be in it.
  useEffect(() => {
    nav.current?.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
  }, [active]);

  return (
    <div className="flex flex-1 flex-col lg:flex-row">
      {/* Below lg: one grouped picker instead of a long strip of links. */}
      <div className="shrink-0 border-b border-border px-4 py-3 sm:px-6 lg:hidden">
        <label className="mx-auto flex max-w-[800px] items-center gap-3 text-sm">
          <span className="shrink-0 font-medium text-muted">Settings</span>
          <select value={active} onChange={(e) => goToHash(e.target.value)} className={`${control} h-10 min-w-0 flex-1 font-medium`}>
            {groups.map((group) => (
              <optgroup key={group} label={group}>
                {areas
                  .filter((a) => a.group === group)
                  .map(({ id, label }) => (
                    <option key={id} value={id}>
                      {label}
                    </option>
                  ))}
              </optgroup>
            ))}
          </select>
        </label>
      </div>
      {/* It stays while the area scrolls, and scrolls by itself when the window is short. */}
      <nav
        ref={nav}
        aria-label="Settings"
        className="hidden w-[208px] shrink-0 self-start overflow-y-auto p-3 lg:sticky lg:top-0 lg:block lg:max-h-[calc(100dvh-58px)]"
      >
        <ul className="flex flex-col gap-0.5">
          {areas.map(({ id, label, group }, i) => (
            <li key={id}>
              {(i === 0 || areas[i - 1].group !== group) && (
                <p className={`px-2.5 pb-1.5 text-xs font-medium text-subtle ${i === 0 ? "pt-1" : "pt-4"}`}>{group}</p>
              )}
              <a
                href={`#${id}`}
                aria-current={id === active ? "page" : undefined}
                className={`flex h-8 items-center whitespace-nowrap rounded-lg px-2.5 text-sm transition-colors ${
                  id === "danger" && id !== active ? "!text-danger " : ""
                }${id === active ? "bg-surface-2 font-semibold text-fg" : "font-medium text-muted hover:bg-surface hover:text-fg"}`}
              >
                {label}
              </a>
            </li>
          ))}
        </ul>
      </nav>
      <div className="min-w-0 flex-1 border-border px-4 py-6 sm:px-6 lg:border-l lg:py-8">{VIEWS[active](has)}</div>
    </div>
  );
}
