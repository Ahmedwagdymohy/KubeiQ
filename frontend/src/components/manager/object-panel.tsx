"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { CloseIcon } from "@/components/icons";
import { INVESTIGABLE, ON_MAP, SELECTS_PODS } from "@/components/manager/kinds";
import { ObjectActions } from "@/components/manager/object-actions";
import { ObjectEvents } from "@/components/manager/object-events";
import { ObjectHistory } from "@/components/manager/object-history";
import { ObjectOverview } from "@/components/manager/object-overview";
import { PodFiles } from "@/components/manager/pod-files";
import { PodLogsView, WorkloadLogs } from "@/components/manager/pod-logs";
import { PodTerminal } from "@/components/manager/pod-terminal";
import { YamlPanel, type YamlDraft } from "@/components/manager/yaml-panel";
import { Tabs } from "@/components/modal";
import { ProductLink } from "@/components/shared/product-link";
import { ErrorState, SkeletonRows } from "@/components/states";
import { useAccess } from "@/hooks/use-access";
import { api, type KindInfo } from "@/lib/api";
import { NAMESPACE_OVERVIEW } from "@/lib/navigation";

export type PanelTab = "overview" | "yaml" | "events" | "logs" | "history" | "terminal" | "files";

/**
 * One object: actions, then Overview, YAML, Events and (for pods and what runs pods) Logs,
 * Terminal and Files. The open tab and the YAML being edited are kept by the page: the tab is in
 * the address, and the draft survives a tab switch.
 */
export function ObjectPanel({
  cluster,
  kind,
  namespace,
  name,
  tab,
  onTab,
  draft,
  onDraft,
  onClose,
}: {
  cluster: string;
  kind: KindInfo;
  namespace: string | null;
  name: string;
  tab: PanelTab;
  onTab: (tab: PanelTab) => void;
  draft: YamlDraft | null;
  onDraft: (draft: YamlDraft | null) => void;
  /** Close the panel (the page asks first when YAML edits are unsaved). */
  onClose: () => void;
}) {
  const ref = { group: kind.group, version: kind.version, resource: kind.resource, namespace, name };
  const detail = useQuery({
    queryKey: ["manager", "object", cluster, ref],
    queryFn: () => api.object(cluster, ref),
    refetchInterval: 15_000,
  });
  const { can } = useAccess();
  const isPod = kind.group === "" && kind.resource === "pods";
  const hasLogs = Boolean(namespace) && can("logs", cluster, namespace) && (isPod || SELECTS_PODS.has(`${kind.group}/${kind.resource}`));
  const shell = isPod && Boolean(namespace) && can("exec", cluster, namespace);
  const files = isPod && Boolean(namespace) && can("files", cluster, namespace);
  // History needs a metrics source on the cluster (Settings, the cluster's Metrics tab).
  const selectsPods = isPod || SELECTS_PODS.has(`${kind.group}/${kind.resource}`);
  const metrics = useQuery({
    queryKey: ["metrics", "status", cluster],
    queryFn: () => api.metricsStatus(cluster),
    enabled: Boolean(namespace) && selectsPods && kind.resource !== "services",
    staleTime: 5 * 60_000,
  });
  const hasHistory = Boolean(metrics.data?.connected);
  const edited = draft !== null && draft.text !== draft.base;
  const tabs: [PanelTab, string][] = [
    ["overview", "Overview"],
    ["yaml", edited ? "YAML (edited)" : "YAML"],
    ["events", "Events"],
    ...(hasLogs ? ([["logs", "Logs"]] as [PanelTab, string][]) : []),
    ...(hasHistory ? ([["history", "History"]] as [PanelTab, string][]) : []),
    ...(shell ? ([["terminal", "Terminal"]] as [PanelTab, string][]) : []),
    ...(files ? ([["files", "Files"]] as [PanelTab, string][]) : []),
  ];
  // A shared link may name a tab this object does not have (or not for this user).
  const active = tabs.some(([id]) => id === tab) ? tab : "overview";
  const scope = `cluster=${encodeURIComponent(cluster)}&namespace=${encodeURIComponent(namespace ?? "")}`;
  const ref_ = namespace ? `${kind.kind}/${namespace}/${name}` : `${kind.kind}/${name}`;

  return (
    <aside className="flex h-full flex-col">
      <div className="flex items-start gap-3 border-b border-border px-6 py-4">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          {/* Below the wide layout the panel covers the list: this is the way back. */}
          <button type="button" onClick={onClose} className="self-start text-sm font-medium text-accent hover:underline xl:hidden">
            ← Back to {kind.label}
          </button>
          <h2 className="break-words font-semibold">{name}</h2>
          <p className="text-sm text-subtle">
            {kind.kind}
            {namespace ? ` in ${namespace}` : ""}
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close details"
          className="rounded p-1 text-subtle transition-colors hover:bg-surface-2 hover:text-fg"
        >
          <CloseIcon width={18} height={18} />
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2 border-b border-border px-6 py-3 empty:hidden">
        {INVESTIGABLE.has(kind.kind) && namespace && can("investigate", cluster, namespace) && (
          <ProductLink
            href={`/doctor?${scope}&focus=${encodeURIComponent(ref_)}`}
            className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink transition-colors hover:bg-accent-strong"
          >
            Investigate
          </ProductLink>
        )}
        {ON_MAP.has(kind.kind) && namespace && (
          <ProductLink
            href={`/map?${scope}&select=${encodeURIComponent(ref_)}`}
            className="rounded-md border border-border px-3 py-1.5 text-sm text-fg transition-colors hover:bg-surface-2"
          >
            Show on Map
          </ProductLink>
        )}
        {kind.kind === "Namespace" && kind.group === "" && (
          <Link
            href={`/manager?cluster=${encodeURIComponent(cluster)}&namespace=${encodeURIComponent(name)}&kind=${NAMESPACE_OVERVIEW}`}
            className="rounded-md border border-border px-3 py-1.5 text-sm text-fg transition-colors hover:bg-surface-2"
          >
            Open Overview
          </Link>
        )}
        <ObjectActions
          cluster={cluster}
          kind={kind}
          objectRef={ref}
          object={detail.data?.object}
          onDeleted={onClose}
        />
      </div>

      <Tabs tabs={tabs} active={active} onChange={onTab} />

      <div className="min-h-0 flex-1 overflow-auto">
        {(active === "overview" || active === "yaml") && detail.error && !detail.data && (
          <ErrorState title={`${name} did not load`} error={detail.error} onRetry={() => detail.refetch()} />
        )}
        {(active === "overview" || active === "yaml") && detail.isPending && <SkeletonRows rows={8} className="p-6" />}
        {detail.data && active === "overview" && <ObjectOverview cluster={cluster} detail={detail.data} kind={kind} />}
        {detail.data && active === "yaml" && (
          <YamlPanel cluster={cluster} kind={kind} detail={detail.data} objectRef={{ namespace, name }} draft={draft} onDraft={onDraft} />
        )}
        {active === "terminal" && shell && namespace && <PodTerminal cluster={cluster} namespace={namespace} pod={name} />}
        {active === "files" && files && namespace && <PodFiles cluster={cluster} namespace={namespace} pod={name} />}
        {active === "history" && hasHistory && namespace && <ObjectHistory cluster={cluster} namespace={namespace} name={name} isPod={isPod} />}
        {active === "events" && <ObjectEvents cluster={cluster} kind={kind.kind} namespace={namespace} name={name} />}
        {active === "logs" &&
          namespace &&
          hasLogs &&
          (isPod ? (
            <PodLogsView cluster={cluster} namespace={namespace} pod={name} />
          ) : (
            <WorkloadLogs cluster={cluster} kind={kind} namespace={namespace} name={name} />
          ))}
      </div>
    </aside>
  );
}
