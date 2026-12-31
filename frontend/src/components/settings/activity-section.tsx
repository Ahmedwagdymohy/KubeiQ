"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Sheet } from "@/components/dialog";
import { CloseIcon, RefreshIcon } from "@/components/icons";
import { ActivityExport, ActivityRecords } from "@/components/settings/activity-records";
import { EvidencePacks } from "@/components/settings/evidence-packs";
import { control, QueryState, secondaryButton, Section } from "@/components/settings/fields";
import { useMediaQuery } from "@/components/shared/use-media-query";
import { EmptyState } from "@/components/states";
import { TimeAgo } from "@/components/ui";
import { useClusterName } from "@/hooks/use-cluster-name";
import { api, type AuditEvent } from "@/lib/api";
import { exactTime } from "@/lib/time";

const ACTIONS: Record<string, string> = {
  "auth.login": "Signed in",
  "auth.password": "Changed their password",
  "auth.sso.access": "Access changed with their company groups",
  "auth.sso.ended": "Lost access: in no listed company group",
  "auth.sso.connect": "Connected their company account",
  "auth.two_factor.asked": "Gave the right password, asked for a code",
  "auth.two_factor.on": "Turned on two-factor sign-in",
  "auth.two_factor.off": "Turned off two-factor sign-in",
  "auth.two_factor.backup_codes": "Created new backup codes",
  "auth.token.create": "Created an API token",
  "auth.token.revoke": "Revoked an API token",
  "auth.token.refused": "Tried a change with an API token",
  "mcp.investigate": "Investigated over MCP",
  "mcp.get_pod_logs": "Read logs over MCP",
  "auth.oauth.connect": "Connected an AI tool",
  "auth.oauth.revoke": "Removed a connected AI tool",
  "fix.propose": "Proposed a change through an AI tool",
  "fix.proposal.approve": "Approved a proposed change",
  "fix.proposal.reject": "Rejected a proposed change",
  "mcp.source.call": "The AI called an outside tool",
  "mcp.source.tool.changed": "An outside tool changed and lost its place",
  "settings.mcp_source.add": "Added an MCP server",
  "settings.mcp_source.edit": "Changed an MCP server",
  "settings.mcp_source.remove": "Removed an MCP server",
  "settings.mcp_source.tools": "Changed the tools the AI may call",
  "user.create": "Added user",
  "user.invite": "Invited",
  "user.update": "Updated user",
  "user.delete": "Removed user",
  "user.two_factor.reset": "Reset two-factor sign-in for",
  "project.create": "Added project",
  "project.update": "Updated project",
  "project.delete": "Deleted project",
  "settings.ai": "Changed the AI settings",
  "settings.ai.connection.add": "Added AI connection",
  "settings.ai.connection.edit": "Edited AI connection",
  "settings.ai.connection.remove": "Removed AI connection",
  "settings.kubeconfig.add": "Added kubeconfig",
  "settings.kubeconfig.delete": "Removed a kubeconfig",
  "settings.kubeconfig.connect": "Connected a cluster",
  "settings.cluster.add": "Connected a cluster",
  "settings.cluster.edit": "Edited a cluster",
  "settings.cluster.remove": "Removed a cluster",
  "settings.changes": "Changed cluster change settings",
  "settings.general": "Changed general settings",
  "settings.notifications.channel": "Saved notification channel",
  "settings.notifications.channel.delete": "Removed a notification channel",
  "settings.notifications.rules": "Changed alert rules",
  "settings.cluster.alerts": "Changed a cluster's alerts",
  "settings.cluster.hide": "Hid a cluster",
  "settings.cluster.show": "Unhid a cluster",
  "settings.activity.clear": "Cleared the activity log",
  "settings.activity.export": "Exported the activity log",
  "settings.activity.retention": "Changed how long activity is kept",
  "settings.activity.stream": "Changed the live activity stream",
  "settings.clusters.remove-all": "Removed all clusters",
  "settings.reset": "Reset the workspace",
  "settings.google": "Changed Google sign-in",
  "role.create": "Added role",
  "role.update": "Changed role",
  "role.delete": "Deleted role",
  "settings.sso": "Changed company sign-in",
  "settings.license.add": "Added a license key",
  "settings.license.remove": "Removed the license key",
  "settings.two_factor": "Changed the two-factor rule",
  "settings.gke": "Changed Google Cloud projects",
  "settings.eks": "Changed AWS regions",
  "settings.aks": "Changed Azure subscriptions",
  "metrics.source.save": "Connected metrics at",
  "metrics.source.remove": "Disconnected metrics",
  "settings.registry.add": "Added image registry",
  "settings.registry.edit": "Changed image registry",
  "settings.registry.remove": "Removed image registry",
  "settings.git.add": "Added Git connection",
  "settings.git.edit": "Changed Git connection",
  "settings.git.remove": "Removed Git connection",
  "settings.git.test": "Tested Git connection",
  "git.pull_request": "Opened a pull request with a fix",
  "chat.settings": "Changed the chat bot",
  "chat.diagnose": "Started a scan from chat for",
  "chat.link": "Linked a chat account on",
  "chat.unlink": "Unlinked a chat account",
  "metrics.source.test": "Tested metrics at",
  "chat.approval": "Decided in chat on",
  "alerts.source.create": "Added alert source",
  "alerts.source.update": "Changed alert source",
  "alerts.source.secret": "Replaced the secret of alert source",
  "alerts.source.delete": "Removed alert source",
  "alerts.refused": "Alert delivery",
  "settings.memory": "Changed how long Team Memory is kept",
  "settings.sharing": "Changed public links",
  "settings.mcp_oauth": "Changed the websites AI tools may return to",
  "security.scan": "Scanned",
  "security.schedule": "Changed the scan schedule of",
  "security.accept": "Accepted the risk of",
  "security.accept.end": "Ended the acceptance of",
  "security.digest": "Changed the weekly security digest",
  "settings.registry_lookup": "Changed registry lookup",
  "report.share.create": "Made a public link to",
  "report.share.revoke": "Revoked a public link to",
  "memory.note": "Edited a note on",
  "memory.dismiss": "Dismissed a rule candidate",
  "runbook.add": "Added the runbook",
  "runbook.edit": "Changed the runbook",
  "runbook.remove": "Removed the runbook",
  "k8s.scale": "Scaled",
  "k8s.restart": "Restarted",
  "k8s.delete": "Deleted",
  "k8s.cordon": "Cordoned",
  "k8s.uncordon": "Uncordoned",
  "k8s.drain": "Drained",
  "k8s.trigger": "Ran",
  "k8s.suspend": "Suspended",
  "k8s.resume": "Resumed",
  "k8s.edit": "Edited",
  "k8s.fix": "Applied a fix to",
  "k8s.fix.undo": "Undid a fix to",
  "k8s.create": "Created",
  "k8s.exec": "Opened a terminal in",
  "k8s.download": "Downloaded",
  "k8s.files": "Browsed files in",
  "k8s.logs": "Read logs of",
  "ai.tool": "The AI model read",
};

const GROUPS: [string, string][] = [
  ["", "All actions"],
  ["auth.", "Sign-ins"],
  ["auth.token.", "API tokens"],
  ["mcp.", "MCP"],
  ["k8s.", "Cluster changes"],
  ["k8s.exec", "Terminals"],
  ["settings.", "Settings"],
  ["alerts.", "Alert intake"],
  ["report.", "Public links"],
  ["user.", "Users"],
  ["project.", "Projects"],
];
const PAGE = 25;

function tone(e: AuditEvent): string {
  if (!e.ok) return "text-danger bg-danger/10";
  if (e.action === "k8s.delete" || e.action.startsWith("settings.reset") || e.action.endsWith(".remove-all")) return "text-danger bg-danger/10";
  if (e.action.startsWith("k8s.")) return "text-warning bg-warning/10";
  if (e.action.startsWith("auth.") || e.action.startsWith("mcp.")) return "text-muted bg-surface-2";
  return "text-accent bg-accent/10";
}

const AREAS: Record<string, string> = { k8s: "Cluster", auth: "Sign-in", settings: "Settings", user: "User", project: "Project", mcp: "MCP", alerts: "Alert intake", memory: "Team Memory", report: "Report" };

/** An action nobody named yet, in words: "k8s.port-forward" reads "Cluster: port forward". */
function humanise(action: string): string {
  const [area, ...rest] = action.split(".");
  const words = rest.join(" ").replace(/[-_]/g, " ").trim();
  const label = AREAS[area] ?? area.charAt(0).toUpperCase() + area.slice(1);
  return words ? `${label}: ${words}` : label;
}

function describe(event: AuditEvent) {
  if (event.action === "auth.login" && !event.ok) return "Failed sign-in";
  if (event.action === "settings.changes" && event.detail) return `Turned cluster changes ${event.detail}`;
  if (event.action === "settings.sharing" && event.detail) return `Turned public links ${event.detail}`;
  if (event.action === "settings.registry_lookup" && event.detail) return `Turned registry lookup ${event.detail}`;
  return ACTIONS[event.action] ?? humanise(event.action);
}

/** An attempt KubeiQ or the cluster turned down. A wrong password already says so in its name. */
const refused = (event: AuditEvent) => !event.ok && event.action !== "auth.login";

/** Settings › Activity: who did what, filterable, paged, with details. Refreshed on demand. */
export function ActivitySection() {
  const [action, setAction] = useState("");
  const [username, setUsername] = useState("");
  const [cluster, setCluster] = useState("");
  const [text, setText] = useState("");
  // What is searched: the typed text once typing pauses, not every keystroke.
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [open, setOpen] = useState<AuditEvent | null>(null);
  const beside = useMediaQuery("(min-width: 1280px)");
  const nameOf = useClusterName();
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });
  const clusters = useQuery({ queryKey: ["clusters", "connected"], queryFn: api.connectedClusters });
  useEffect(() => {
    const timer = setTimeout(() => {
      setQ(text.trim());
      setPage(0);
    }, 300);
    return () => clearTimeout(timer);
  }, [text]);
  const filters = { action: action || undefined, username: username || undefined, cluster_id: cluster || undefined, q: q || undefined };
  const search = useQuery({
    queryKey: ["audit", action, username, cluster, q, page],
    queryFn: () => api.searchAudit({ ...filters, offset: page * PAGE, limit: PAGE }),
    placeholderData: keepPreviousData,
  });
  const total = search.data?.total ?? 0;
  const from = total ? page * PAGE + 1 : 0;
  const to = Math.min(total, (page + 1) * PAGE);
  const filtered = Boolean(action || username || cluster || q);
  const reset = (fn: () => void) => {
    fn();
    setPage(0);
  };
  const clear = () => {
    setAction("");
    setUsername("");
    setCluster("");
    setText("");
    setQ("");
    setPage(0);
  };
  const where = (e: AuditEvent) => [e.cluster_id ? nameOf(e.cluster_id) : "", e.namespace ?? ""].filter(Boolean).join(" / ");

  return (
    <Section id="activity" title="Activity" description="Sign-ins, settings and access changes, and every change made to a cluster, newest first">
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap gap-2">
          <select aria-label="Action" value={action} onChange={(e) => reset(() => setAction(e.target.value))} className={control}>
            {GROUPS.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
          <select aria-label="User" value={username} onChange={(e) => reset(() => setUsername(e.target.value))} className={control}>
            <option value="">Everyone</option>
            {users.data?.users.map((u) => (
              <option key={u.id} value={u.username}>
                {u.username}
              </option>
            ))}
          </select>
          <select aria-label="Cluster" value={cluster} onChange={(e) => reset(() => setCluster(e.target.value))} className={control}>
            <option value="">All clusters</option>
            {clusters.data?.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
          <input
            type="search"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Search target or detail"
            aria-label="Search activity"
            className={`${control} min-w-40 max-w-56 flex-1`}
          />
          <span className="ml-auto flex gap-2">
            <button type="button" className={`${secondaryButton} h-8 px-3`} onClick={() => search.refetch()} disabled={search.isFetching}>
              <RefreshIcon width={14} height={14} className={search.isFetching ? "animate-spin" : ""} />
              Refresh
            </button>
            <ActivityExport filters={filters} />
          </span>
        </div>
        <div className="flex items-start gap-4">
          <div className="min-w-0 flex-1 rounded-lg border border-border bg-bg">
            {!search.data && (
              <div className="p-4">
                <QueryState query={search} rows={8} title="Activity did not load" />
              </div>
            )}
            {search.data && search.isError && (
              <p role="alert" className="border-b border-border/70 px-4 py-2.5 text-sm text-danger">
                Could not refresh: {(search.error as Error).message}
              </p>
            )}
            {search.data?.items.length === 0 && (
              <EmptyState
                title={filtered ? "Nothing matches these filters" : "No activity yet"}
                text={filtered ? undefined : "Sign-ins, settings changes and cluster changes appear here as they happen"}
                action={
                  filtered ? (
                    <button type="button" className={secondaryButton} onClick={clear}>
                      Clear Filters
                    </button>
                  ) : (
                    <button type="button" className={secondaryButton} onClick={() => search.refetch()}>
                      Refresh
                    </button>
                  )
                }
              />
            )}
            <ul className="flex flex-col divide-y divide-border/70">
              {search.data?.items.map((e) => (
                <li key={e.id}>
                  <button
                    type="button"
                    onClick={() => setOpen(e)}
                    className={`grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-0.5 px-4 py-2.5 text-left text-sm transition-colors ${open?.id === e.id ? "bg-surface-2" : "hover:bg-surface"}`}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${tone(e)}`}>{describe(e)}</span>
                      {refused(e) && <span className="shrink-0 rounded-full border border-danger/40 px-2 py-0.5 text-[11px] font-semibold text-danger">Refused</span>}
                      <span className="truncate font-mono text-[13px]">{e.target ?? ""}</span>
                    </span>
                    <TimeAgo value={e.created_at} className="text-xs tabular-nums text-subtle" />
                    <span className="truncate text-xs text-muted">{[e.username, where(e)].filter(Boolean).join(" · ")}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
          {open && beside && (
            <aside className="flex w-72 shrink-0 flex-col gap-3 rounded-lg border border-border bg-bg p-4 text-sm">
              <div className="flex items-start gap-2">
                <span className="flex-1 font-medium">{describe(open)}</span>
                <button type="button" onClick={() => setOpen(null)} aria-label="Close details" className="rounded text-subtle hover:text-fg">
                  <CloseIcon width={16} height={16} />
                </button>
              </div>
              <EventDetails event={open} cluster={nameOf(open.cluster_id)} />
            </aside>
          )}
        </div>
        {open && !beside && (
          <Sheet title={describe(open)} onClose={() => setOpen(null)}>
            <div className="p-4 text-sm">
              <EventDetails event={open} cluster={nameOf(open.cluster_id)} />
            </div>
          </Sheet>
        )}
        <div className="flex items-center justify-between text-sm text-muted">
          <span>{total ? `Showing ${from} to ${to} of ${total}` : ""}</span>
          <span className="flex gap-2">
            <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className={`${secondaryButton} h-8 px-3`}>
              Previous
            </button>
            <button type="button" disabled={to >= total} onClick={() => setPage(page + 1)} className={`${secondaryButton} h-8 px-3`}>
              Next
            </button>
          </span>
        </div>
        <ActivityRecords />
        <EvidencePacks />
      </div>
    </Section>
  );
}

function EventDetails({ event, cluster }: { event: AuditEvent; cluster: string }) {
  const rows: [string, string | null][] = [
    ["When", exactTime(event.created_at)],
    ["Who", event.username],
    ["Target", event.target],
    ["Cluster", cluster || null],
    ["Namespace", event.namespace],
    ["Result", event.ok ? "Succeeded" : event.action === "auth.login" ? "Failed" : "Refused"],
    ["Detail", event.detail],
  ];
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5">
      {rows
        .filter(([, v]) => v)
        .map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-subtle">{k}</dt>
            <dd className={`break-words ${k === "Result" && !event.ok ? "font-medium text-danger" : ""}`}>{v}</dd>
          </div>
        ))}
    </dl>
  );
}
