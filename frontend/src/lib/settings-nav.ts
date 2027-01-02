/**
 * Settings areas, grouped by what someone comes to do. Each opens its own view at /settings#<id>;
 * the id is part of links in docs and messages, so an area keeps it when it changes group.
 */
export const SETTINGS_AREAS = [
  { id: "general", label: "General", admin: true, group: "Workspace" },
  { id: "clusters", label: "Clusters", admin: true, group: "Workspace" },
  { id: "projects", label: "Projects", admin: true, group: "Workspace" },
  { id: "users", label: "Users", admin: true, group: "Workspace" },
  { id: "signin", label: "Sign-In", admin: true, group: "Workspace" },
  { id: "changes", label: "Cluster Changes", admin: true, group: "Workspace" },
  { id: "ai", label: "AI Model", admin: true, group: "Diagnosis" },
  { id: "runbooks", label: "Runbooks", admin: true, group: "Diagnosis" },
  { id: "memory", label: "Team Memory", admin: true, group: "Diagnosis" },
  { id: "notifications", label: "Notifications", admin: true, group: "Alerts" },
  { id: "alerts", label: "Alert Intake", admin: true, group: "Alerts" },
  { id: "chat", label: "Chat Bot", admin: true, group: "Alerts" },
  { id: "git", label: "Git", admin: true, group: "Connections" },
  { id: "logs", label: "Log Sources", admin: true, group: "Connections" },
  { id: "mcp-sources", label: "MCP Sources", admin: true, group: "Connections" },
  { id: "registries", label: "Image Registries", admin: true, group: "Connections" },
  { id: "account", label: "Account", admin: false, group: "You" },
  { id: "appearance", label: "Appearance", admin: false, group: "You" },
  { id: "tokens", label: "API Tokens", admin: false, group: "You" },
  { id: "sharing", label: "Shared Links", admin: false, group: "You" },
  { id: "activity", label: "Activity", admin: true, group: "System" },
  { id: "license", label: "License", admin: true, group: "System" },
  { id: "about", label: "About", admin: true, group: "System" },
  { id: "danger", label: "Danger Zone", admin: true, group: "System" },
] as const;

export type SettingsArea = (typeof SETTINGS_AREAS)[number]["id"];

export function settingsAreas(admin: boolean) {
  return SETTINGS_AREAS.filter((a) => admin || !a.admin);
}

/** The area named by the URL hash, or the first one this user may open. */
export function areaFromHash(hash: string, admin: boolean): SettingsArea {
  const id = hash.replace(/^#/, "");
  const areas = settingsAreas(admin);
  return (areas.find((a) => a.id === id) ?? areas[0]).id;
}
