"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type CSSProperties } from "react";

import { Modal, useConfirm } from "@/components/dialog";
import { PlusIcon, RefreshIcon } from "@/components/icons";
import { DEFAULT_KIND, kindKey } from "@/components/manager/kinds";
import { HelmReleasePanel } from "@/components/manager/helm-release-panel";
import { GitOpsAppPanel, GitOpsApps } from "@/components/manager/gitops-apps";
import { Rollouts } from "@/components/manager/rollouts";
import { HelmReleases } from "@/components/manager/helm-releases";
import { KindSidebar } from "@/components/manager/kind-sidebar";
import { Tabs } from "@/components/modal";
import { NamespacePicker } from "@/components/shared/namespace-picker";
import { NamespaceOverviewPage } from "@/components/manager/namespace-overview";
import { ObjectPanel, type PanelTab } from "@/components/manager/object-panel";
import { ResourceTable } from "@/components/manager/resource-table";
import { CreateFromYaml, type YamlDraft } from "@/components/manager/yaml-panel";
import { control, primaryButton, secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { Command, CommandBar, PageHeader } from "@/components/ui";
import { useCanEdit } from "@/hooks/use-can-edit";
import { useAllNamespaces, useMe } from "@/hooks/use-me";
import { usePreference } from "@/hooks/use-preferences";
import { api } from "@/lib/api";
import { findResource, GITOPS_APPS, HELM_RELEASES, NAMESPACE_OVERVIEW, ROLLOUTS } from "@/lib/navigation";
import { resolveCluster, setClusterScope, useClusterPicked, useClusterScope } from "@/lib/scope";

type Selected = { namespace: string | null; name: string };

const PANEL_DEFAULT = 640;
const PANEL_MIN = 420;
const PANEL_MAX = 1200;
const PANEL_STEP = 32;
const clampPanel = (width: number) => Math.min(PANEL_MAX, Math.max(PANEL_MIN, Math.round(width)));

/**
 * The details panel's width beside the table (wide screens), saved per user. Drag the handle, or
 * focus it and use the arrow keys; Home and End jump to the widest and narrowest.
 */
function usePanelWidth() {
  const [saved, save] = usePreference<number>("manager.panel", PANEL_DEFAULT);
  const [dragging, setDragging] = useState<number | null>(null);
  const width = clampPanel(dragging ?? (typeof saved === "number" ? saved : PANEL_DEFAULT));

  const startDrag = (event: React.PointerEvent) => {
    event.preventDefault();
    const startX = event.clientX;
    let latest = width;
    const move = (e: PointerEvent) => {
      // The panel is on the right: dragging left makes it wider.
      latest = clampPanel(width + startX - e.clientX);
      setDragging(latest);
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      save(latest);
      setDragging(null);
    };
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    const next =
      event.key === "ArrowLeft"
        ? width + PANEL_STEP
        : event.key === "ArrowRight"
          ? width - PANEL_STEP
          : event.key === "Home"
            ? PANEL_MAX
            : event.key === "End"
              ? PANEL_MIN
              : null;
    if (next === null) return;
    event.preventDefault();
    save(clampPanel(next));
  };

  return { width, startDrag, onKeyDown };
}

export function ClusterManager() {
  const params = useSearchParams();
  const router = useRouter();
  const toast = useToast();
  const confirm = useConfirm();
  const me = useMe();
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const [chosen, setChosen] = useState<string | null>(() => params.get("cluster"));
  // null: not chosen yet, so the cluster's default namespace applies ("" is All namespaces).
  const [picked, setNamespace] = useState<string | null>(() => params.get("namespace"));
  const [kindId, setKindId] = useState(() => params.get("kind") ?? DEFAULT_KIND);
  const [selected, setSelected] = useState<Selected | null>(() => {
    const name = params.get("name");
    return name ? { namespace: params.get("in") || null, name } : null;
  });
  // The open tab is part of the address, so a logs view can be shared.
  const [tab, setTab] = useState<PanelTab>(() => (params.get("tab") as PanelTab | null) ?? "overview");
  // The YAML being edited lives here, above the panel's tabs: switching tabs keeps it, and
  // leaving the object with unsaved edits asks first.
  const [draft, setDraft] = useState<YamlDraft | null>(null);
  const unsaved = draft !== null && draft.text !== draft.base;

  // The sidebar and the command palette link here with a new kind or object: follow the URL
  // when it changes from outside (adjusting state during render).
  const linked = `${params.get("kind") ?? ""}|${params.get("name") ?? ""}|${params.get("in") ?? ""}|${params.get("cluster") ?? ""}|${params.get("tab") ?? ""}`;
  const [lastLinked, setLastLinked] = useState(linked);
  if (linked !== lastLinked) {
    setLastLinked(linked);
    const name = params.get("name");
    const nextKind = params.get("kind") ?? DEFAULT_KIND;
    if (nextKind !== kindId) setKindId(nextKind);
    const nextSelected = name ? { namespace: params.get("in") || null, name } : null;
    if (nextSelected?.name !== selected?.name || nextSelected?.namespace !== selected?.namespace || nextKind !== kindId) {
      setSelected(nextSelected);
      // The link already moved on; a draft of the object it left cannot be kept.
      setDraft(null);
    }
    const nextTab = (params.get("tab") as PanelTab | null) ?? "overview";
    if (nextTab !== tab) setTab(nextTab);
    if (params.get("cluster") && params.get("cluster") !== chosen) setChosen(params.get("cluster"));
    if (params.get("namespace") !== null && params.get("namespace") !== picked)
      setNamespace(params.get("namespace"));
  }

  const [creating, setCreating] = useState(false);
  const panel = usePanelWidth();

  const scoped = useClusterScope();
  const cluster = chosen ?? resolveCluster(clusters.data, scoped);

  // A ?cluster= link puts that cluster in scope for the other products too.
  useEffect(() => {
    const linked = params.get("cluster");
    if (linked) setClusterScope(linked, false);
  }, [params]);

  // Closing the tab or reloading with unsaved YAML: the browser asks.
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);

  const allNamespaces = useAllNamespaces(cluster);
  const namespaces = useQuery({
    queryKey: ["namespaces", cluster],
    queryFn: () => api.namespaces(cluster!),
    enabled: Boolean(cluster),
  });
  const kinds = useQuery({
    queryKey: ["manager", "kinds", cluster],
    queryFn: () => api.kinds(cluster!),
    enabled: Boolean(cluster),
    staleTime: 5 * 60_000,
  });
  const namespace = picked ?? clusters.data?.find((c) => c.id === cluster)?.namespace ?? "";
  const scope = allNamespaces ? namespace : namespace || (namespaces.data?.[0] ?? "");
  const kind = kinds.data?.flatMap((c) => c.kinds).find((k) => kindKey(k) === kindId) ?? null;
  const overview = kindId === NAMESPACE_OVERVIEW;
  const helm = kindId === HELM_RELEASES;
  const gitops = kindId === GITOPS_APPS;
  const rollouts = kindId === ROLLOUTS;
  const page = overview || helm || gitops || rollouts;
  // Workloads, Services and Storage are pages of their own, with their kinds as tabs.
  const found = findResource(kindId)?.group;
  const group = found?.tabs ? found : null;
  const served = new Map(kinds.data?.flatMap((c) => c.kinds).map((k) => [`${k.group || "core"}/${k.resource}`, k]));
  const tabs = (group?.items ?? []).flatMap(({ kind: key, label }): [string, string][] => {
    const [api_, , resource] = key.split("/");
    const k = served.get(`${api_}/${resource}`);
    return k && (allNamespaces || k.namespaced) ? [[kindKey(k), label]] : [];
  });
  const queryClient = useQueryClient();
  const canCreate = useCanEdit(cluster ?? "", scope || null);

  const sync = (next: {
    cluster?: string | null;
    namespace?: string;
    kind?: string;
    selected?: Selected | null;
    tab?: PanelTab;
  }) => {
    const q = new URLSearchParams();
    const c = next.cluster !== undefined ? next.cluster : cluster;
    const ns = next.namespace ?? namespace;
    const k = next.kind ?? kindId;
    const sel = next.selected !== undefined ? next.selected : selected;
    const t = next.tab ?? tab;
    if (c) q.set("cluster", c);
    if (ns) q.set("namespace", ns);
    if (k !== DEFAULT_KIND) q.set("kind", k);
    if (sel) {
      q.set("name", sel.name);
      if (sel.namespace) q.set("in", sel.namespace);
      if (t !== "overview") q.set("tab", t);
    }
    router.replace(`/manager?${q.toString()}`, { scroll: false });
  };

  /** True when it is fine to leave the open object: nothing unsaved, or the user said discard. */
  const leave = async () => {
    if (unsaved) {
      const ok = await confirm({
        title: "Discard Your YAML Changes?",
        text: `Your edits to ${selected?.name ?? "this object"} have not been applied. Leaving now loses them`,
        action: "Discard",
      });
      if (!ok) return false;
    }
    setDraft(null);
    return true;
  };

  useClusterPicked((id) => {
    setChosen(id);
    setNamespace(null);
    setSelected(null);
    setDraft(null);
    setTab("overview");
    sync({ cluster: id, namespace: "", selected: null, tab: "overview" });
  });

  const pickNamespace = async (ns: string) => {
    if (!(await leave())) return;
    setNamespace(ns);
    setSelected(null);
    setTab("overview");
    sync({ namespace: ns, selected: null, tab: "overview" });
  };

  const pickKind = async (k: string) => {
    if (!(await leave())) return;
    setKindId(k);
    setSelected(null);
    setTab("overview");
    sync({ kind: k, selected: null, tab: "overview" });
  };

  const select = async (next: Selected | null) => {
    if (next && next.name === selected?.name && next.namespace === (selected?.namespace ?? null)) return;
    if (!(await leave())) return;
    setSelected(next);
    setTab("overview");
    sync({ selected: next, tab: "overview" });
  };

  const openTab = (next: PanelTab) => {
    setTab(next);
    sync({ tab: next });
  };

  const admin = me.data?.role === "admin";
  if (clusters.isPending) return <SkeletonRows rows={8} className="p-6" />;
  if (clusters.error) return <ErrorState title="Your clusters did not load" error={clusters.error} onRetry={() => clusters.refetch()} className="flex-1" />;
  if (!cluster)
    return (
      <EmptyState
        className="flex-1"
        title="No Cluster Connected"
        text={admin ? "Connect a cluster and Cluster Manager lists everything in it" : "Ask an admin to connect a cluster or add you to a project"}
        action={
          admin && (
            <Link href="/settings#clusters" className={secondaryButton}>
              Connect a Cluster
            </Link>
          )
        }
      />
    );

  const kindSelect = (className: string) => (
    <select aria-label="Kind" value={kind || page ? kindId : ""} onChange={(e) => pickKind(e.target.value)} className={`${control} ${className}`}>
      {!kind && !page && <option value="">Pick a kind</option>}
      <option value={NAMESPACE_OVERVIEW}>Namespace Overview</option>
      <option value={HELM_RELEASES}>Helm Releases</option>
      <option value={GITOPS_APPS}>GitOps</option>
      <option value={ROLLOUTS}>Rollouts</option>
      {kinds.data?.map((category) => (
        <optgroup key={category.name} label={category.name}>
          {category.kinds
            .filter((k) => allNamespaces || k.namespaced)
            .map((k) => (
              <option key={kindKey(k)} value={kindKey(k)}>
                {k.label}
              </option>
            ))}
        </optgroup>
      ))}
    </select>
  );

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col">
      {/* On a narrow screen an open object takes the whole page. */}
      <div className={`flex flex-col ${selected && (kind || helm || gitops) ? "max-xl:hidden" : ""}`}>
      <div className="px-4 pb-4 pt-4 sm:px-6 sm:pt-6">
        <PageHeader
          title={group?.tabs?.title ?? "All Resources"}
          subline={group?.tabs?.subline ?? "Everything this cluster holds, by kind"}
        />
      </div>
      <CommandBar flush end={<span className="hidden sm:inline">{canCreate ? "Changes are on" : "Read-only by default"}</span>}>
        <div className="pl-2 pr-1">
        <NamespacePicker
          value={scope}
          namespaces={namespaces.data ?? []}
          allowAll={allNamespaces}
          loading={namespaces.isPending}
          disabled={kind ? !kind.namespaced : false}
          onChange={pickNamespace}
        />
        </div>
        {!group && kindSelect("md:hidden")}
        {canCreate && (
          <Command icon={<PlusIcon />} onClick={() => setCreating(true)}>
            Create
          </Command>
        )}
        <Command icon={<RefreshIcon />} onClick={() => void queryClient.invalidateQueries({ queryKey: ["manager"] })}>
          Refresh
        </Command>
      </CommandBar>
      {group && <Tabs tabs={tabs} active={kind ? kindKey(kind) : kindId} onChange={pickKind} />}
      </div>

      <div className="flex min-h-0 flex-1">
        {!group && (
          <KindSidebar
            categories={kinds.data ?? []}
            loading={kinds.isPending}
            error={kinds.error?.message}
            activeKey={kindId}
            allNamespaces={allNamespaces}
            onSelect={pickKind}
          />
        )}
        <div className="flex min-w-0 flex-1">
          <div className={`min-w-0 flex-1 ${selected && (kind || helm || gitops) ? "hidden xl:block" : ""} ${overview ? "overflow-y-auto" : ""}`}>
            {overview && (
              <NamespaceOverviewPage
                cluster={cluster}
                namespace={scope}
                namespaces={namespaces.data ?? []}
                loading={namespaces.isPending}
                onNamespace={pickNamespace}
                onKind={pickKind}
              />
            )}
            {helm && (
              <HelmReleases
                key={`${cluster}|${scope}`}
                cluster={cluster}
                namespace={scope || null}
                selected={selected}
                allNamespaces={allNamespaces}
                onSelect={select}
                onNamespace={pickNamespace}
              />
            )}
            {rollouts && <Rollouts key={`${cluster}|${scope}`} cluster={cluster} namespace={scope || null} allNamespaces={allNamespaces} onNamespace={pickNamespace} />}
            {gitops && (
              <GitOpsApps
                key={`${cluster}|${scope}`}
                cluster={cluster}
                namespace={scope || null}
                selected={selected}
                allNamespaces={allNamespaces}
                onSelect={select}
                onNamespace={pickNamespace}
              />
            )}
            {kind && (
              <ResourceTable
                key={`${cluster}|${kindId}|${scope}`}
                cluster={cluster}
                kind={kind}
                namespace={kind.namespaced ? scope || null : null}
                selected={selected}
                onSelect={select}
                onNamespace={pickNamespace}
              />
            )}
            {!page && kinds.isPending && <SkeletonRows rows={10} className="p-6" />}
            {!page && kinds.error && <ErrorState title="The kinds of this cluster did not load" error={kinds.error} onRetry={() => kinds.refetch()} className="h-full" />}
            {!page && kinds.data && !kind && (
              <EmptyState
                className="h-full"
                title="This Cluster Does Not Have That Kind"
                text="The link points to a kind this cluster does not serve, or one you may not list. Pick another one"
                action={
                  <div className="flex flex-wrap items-center justify-center gap-2">
                    <button type="button" className={primaryButton} onClick={() => pickKind(DEFAULT_KIND)}>
                      Show Pods
                    </button>
                    {kindSelect("")}
                  </div>
                }
              />
            )}
          </div>
          {(kind || helm || gitops) && selected && (
            <div
              className="relative w-full min-w-0 border-l border-border xl:w-[var(--panel)] xl:max-w-[calc(100%-18rem)] xl:shrink-0"
              style={{ "--panel": `${panel.width}px` } as CSSProperties}
            >
              <div
                role="separator"
                tabIndex={0}
                aria-orientation="vertical"
                aria-label="Resize details"
                aria-valuenow={panel.width}
                aria-valuemin={PANEL_MIN}
                aria-valuemax={PANEL_MAX}
                title="Drag to resize, or use the arrow keys"
                onPointerDown={panel.startDrag}
                onKeyDown={panel.onKeyDown}
                className="absolute -left-1 top-0 z-20 hidden h-full w-2 cursor-col-resize touch-none transition-colors hover:bg-accent/40 focus-visible:bg-accent/40 xl:block"
              />
              {helm && <HelmReleasePanel key={`${cluster}|${selected.namespace}|${selected.name}`} cluster={cluster} namespace={selected.namespace ?? scope} name={selected.name} onClose={() => select(null)} />}
              {gitops && selected.namespace && (
                <GitOpsAppPanel key={`${cluster}|${selected.namespace}|${selected.name}`} cluster={cluster} namespace={selected.namespace} name={selected.name} onClose={() => select(null)} />
              )}
              {kind && (
                <ObjectPanel
                  key={`${cluster}|${kindId}|${selected.namespace}|${selected.name}`}
                  cluster={cluster}
                  kind={kind}
                  namespace={selected.namespace}
                  name={selected.name}
                  tab={tab}
                  onTab={openTab}
                  draft={draft}
                  onDraft={setDraft}
                  onClose={() => select(null)}
                />
              )}
            </div>
          )}
        </div>
      </div>
      {creating && (
        <Modal title="Create from YAML" description="Paste one Kubernetes object. KubeiQ validates it with the API server first" onClose={() => setCreating(false)} wide>
          <CreateFromYaml
            cluster={cluster}
            namespace={scope || null}
            onDone={(message) => {
              setCreating(false);
              toast(message);
            }}
          />
        </Modal>
      )}
    </div>
  );
}
