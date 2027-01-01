"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
} from "react";

import { AutofixRequests } from "@/components/doctor/autofix-requests";
import { NoCluster, ScanBar, SuggestedScopes } from "@/components/doctor/cluster-panel";
import { HistoryList } from "@/components/doctor/history-list";
import { AskKubeiQ } from "@/components/doctor/incident-chat";
import { IncidentList, initialIncident } from "@/components/doctor/incident-list";
import { ProgressTimeline } from "@/components/doctor/progress-timeline";
import { PrintableReport, ShareReport } from "@/components/doctor/report";
import { RefreshIcon } from "@/components/icons";
import { secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, Skeleton, SkeletonRows } from "@/components/states";
import { Dot, PageHeader, TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useClusterName } from "@/hooks/use-cluster-name";
import { useInvestigation, type ScanScope } from "@/hooks/use-investigation";
import {
  api,
  type Cluster,
  type Investigation,
  type InvestigationStatus,
  type ProgressEvent,
  type Recall,
  type RunbookShown,
  type Report,
} from "@/lib/api";
import { resolveCluster, setClusterScope, useClusterPicked, useClusterScope } from "@/lib/scope";

const SIDEBAR_KEY = "kubeiq-sidebar-width";
const SIDEBAR_MIN = 280;
const SIDEBAR_MAX = 560;
const SIDEBAR_DEFAULT = 340;

function readSavedWidth(): number {
  try {
    const saved = Number(localStorage.getItem(SIDEBAR_KEY));
    return saved >= SIDEBAR_MIN && saved <= SIDEBAR_MAX ? saved : SIDEBAR_DEFAULT;
  } catch {
    return SIDEBAR_DEFAULT;
  }
}

function subscribeToWidth(onChange: () => void): () => void {
  window.addEventListener("storage", onChange);
  window.addEventListener(SIDEBAR_KEY, onChange);
  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener(SIDEBAR_KEY, onChange);
  };
}

/** Sidebar width: saved per browser; the server renders the default, the client the saved value. */
function useSidebarWidth() {
  const saved = useSyncExternalStore(subscribeToWidth, readSavedWidth, () => SIDEBAR_DEFAULT);
  const [dragging, setDragging] = useState<number | null>(null);
  const width = dragging ?? saved;

  const startDrag = useCallback(
    (event: React.PointerEvent) => {
      event.preventDefault();
      const startX = event.clientX;
      let latest = width;
      const move = (e: PointerEvent) => {
        latest = Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, width + e.clientX - startX));
        setDragging(latest);
      };
      const stop = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", stop);
        document.body.style.cursor = "";
        try {
          localStorage.setItem(SIDEBAR_KEY, String(latest));
        } catch {
          // storage unavailable; width resets on reload
        }
        window.dispatchEvent(new Event(SIDEBAR_KEY));
        setDragging(null);
      };
      document.body.style.cursor = "col-resize";
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", stop);
    },
    [width],
  );

  return { width, startDrag };
}

/** Cluster Doctor, for people whose role includes investigating in at least one place. */
export function Doctor() {
  if (useAccess().somewhere("investigate")) return <DoctorView />;
  return (
    <EmptyState
      className="flex-1"
      title="Your Role Does Not Include Investigations"
      text="An admin can give you a role that does, in Settings under Projects"
    />
  );
}

function DoctorView() {
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const router = useRouter();
  const params = useSearchParams();
  // Deep link from Cluster Map: ?cluster=..&namespace=..&focus=<workload ref> starts a scan.
  const [chosen, setChosen] = useState<string | null>(() => params.get("cluster"));
  const [namespace, setNamespace] = useState(() => params.get("namespace") ?? "");
  const [focus] = useState(() => params.get("focus"));
  const investigation = useInvestigation();
  const { width, startDrag } = useSidebarWidth();
  const linkedId = params.get("id");
  const openedLink = useRef(false);
  const results = useRef<HTMLDivElement>(null);
  const scoped = useClusterScope();

  // On a phone the results sit below the controls: bring them into view when they change.
  const showResults = useCallback(() => {
    requestAnimationFrame(() => {
      const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      results.current?.scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
    });
  }, []);

  // The controls follow the scan on screen: its cluster and its namespace are the ones selected.
  const known = clusters.data;
  const follow = useCallback((opened: Investigation | null) => {
    if (!opened) return;
    setNamespace(opened.namespace ?? "");
    setChosen(opened.cluster_id);
  }, []);

  // The top bar follows too, as long as that cluster is still connected.
  const shownCluster = investigation.investigation?.cluster_id ?? null;
  const shownExists = Boolean(shownCluster && known?.some((c) => c.id === shownCluster));
  useEffect(() => {
    if (shownCluster && shownExists) setClusterScope(shownCluster, false);
  }, [shownCluster, shownExists]);

  // A ?cluster= link puts that cluster in scope for the other products too.
  useEffect(() => {
    const cluster = params.get("cluster");
    if (cluster) setClusterScope(cluster, false);
  }, [params]);

  useEffect(() => {
    const cluster = params.get("cluster");
    if (cluster && !linkedId && !openedLink.current) {
      openedLink.current = true;
      investigation.start(cluster, params.get("namespace") || null);
      showResults();
    }
  }, [params, linkedId, investigation, showResults]);

  // Open an investigation from a shared link (?id=...) once on load.
  useEffect(() => {
    if (linkedId && !openedLink.current) {
      openedLink.current = true;
      void investigation.open(linkedId).then(follow);
    }
  }, [linkedId, investigation, follow]);

  // Keep the URL in sync so the current investigation can be shared.
  useEffect(() => {
    if (investigation.id && investigation.id !== linkedId) {
      const keep = focus ? `&focus=${encodeURIComponent(focus)}` : "";
      router.replace(`/doctor?id=${investigation.id}${keep}`, { scroll: false });
    }
  }, [investigation.id, linkedId, router, focus]);

  // The cluster in scope comes from the top bar; a link or an opened scan can name another one.
  const selected =
    chosen && (!known || known.some((c) => c.id === chosen)) ? chosen : resolveCluster(known, scoped);
  const cluster = known?.find((c) => c.id === selected) ?? null;

  useClusterPicked((id) => {
    setChosen(id);
    setNamespace("");
  });

  const scan = (clusterId: string, ns: string | null) => {
    setNamespace(ns ?? "");
    void investigation.start(clusterId, ns);
    showResults();
  };
  const openPast = (id: string) =>
    void investigation.open(id).then((opened) => {
      follow(opened);
      if (opened) showResults();
    });
  const retry = () =>
    void (investigation.id ? investigation.open(investigation.id) : investigation.retry()).then(follow);

  const finished = investigation.investigation?.report ? investigation.investigation : null;
  const waitingForLink = linkedId && !investigation.status && !investigation.error;
  const welcome = (
    <Welcome
      loading={clusters.isPending}
      cluster={cluster}
      running={investigation.running}
      onScan={(ns) => cluster && scan(cluster.id, ns || null)}
    />
  );

  return (
    <div className="flex min-h-full flex-1 flex-col">
      <div className="px-4 pb-4 pt-4 sm:px-6 sm:pt-6">
        <PageHeader title="Cluster Doctor" subline="Finds what is broken, why, and the command that fixes it" />
      </div>
      <ScanBar
        clusters={clusters}
        cluster={cluster}
        namespace={namespace}
        running={investigation.running}
        onNamespace={setNamespace}
        onInvestigate={(ns) => cluster && scan(cluster.id, ns || null)}
      />
      <AutofixRequests />
      <div
        style={{ "--sidebar": `${width}px` } as CSSProperties}
        className="grid w-full flex-1 grid-cols-[minmax(0,1fr)] gap-px bg-border max-lg:grid-rows-[auto_1fr] lg:grid-cols-[var(--sidebar)_minmax(0,1fr)]"
      >
        {/* Below lg the results sit right under Investigate, above the history. */}
        <div className="relative flex min-w-0 flex-col max-lg:order-2">
          <div className="min-w-0 flex-1 bg-bg">
            <HistoryList
              activeId={investigation.id}
              loadingId={investigation.loadingId}
              cluster={cluster?.id ?? null}
              onOpen={openPast}
            />
          </div>
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize sidebar"
            onPointerDown={startDrag}
            className="absolute -right-1 top-0 hidden h-full w-2 cursor-col-resize transition-colors hover:bg-accent/40 lg:block"
          />
        </div>

        <div
          ref={results}
          aria-busy={investigation.loading || investigation.running}
          className={`flex min-w-0 scroll-mt-4 flex-col gap-px transition-opacity ${
            investigation.loading ? "opacity-60" : ""
          }`}
        >
          {waitingForLink ? (
            <ResultSkeleton />
          ) : investigation.error ? (
            <>
              <ErrorState
                className="bg-bg"
                title={
                  investigation.notFound
                    ? "Investigation Not Found"
                    : investigation.id
                      ? "The result did not load"
                      : investigation.scope
                        ? "The scan did not start"
                        : "This investigation did not load"
                }
                error={
                  investigation.notFound
                    ? "It may have been removed, or it is on a cluster you cannot see. Start a new scan or open one from the list"
                    : investigation.error
                }
                onRetry={investigation.notFound ? undefined : retry}
              />
              {investigation.status ? <div className="flex-1 bg-bg" /> : welcome}
            </>
          ) : !investigation.status ? (
            welcome
          ) : (
            <PrintableReport investigationId={finished?.id ?? null}>
              {investigation.scope && (
                <ScanHeader
                  scope={investigation.scope}
                  ranAt={investigation.running ? null : (investigation.investigation?.created_at ?? null)}
                  running={investigation.running}
                  onRerun={() => investigation.scope && scan(investigation.scope.clusterId, investigation.scope.namespace)}
                  shareId={finished?.id ?? null}
                />
              )}
              {investigation.investigation?.from_alert && <AnsweredAlerts investigationId={investigation.investigation.id} />}
              <Steps
                key={investigation.id ?? "new"}
                events={investigation.events}
                status={investigation.status}
              />
              {investigation.investigation && (
                <Results investigation={investigation.investigation} focus={focus} />
              )}
              <div className="flex-1 bg-bg" />
            </PrintableReport>
          )}
        </div>
      </div>
    </div>
  );
}

/** What is on screen: which cluster and namespace were scanned, when, and a way to scan again. */
function ScanHeader({
  scope,
  ranAt,
  running,
  onRerun,
  shareId,
}: {
  scope: ScanScope;
  ranAt: string | null;
  running: boolean;
  onRerun: () => void;
  /** The investigation to share, once it has a result. */
  shareId: string | null;
}) {
  const nameOf = useClusterName();
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3 bg-bg px-6 py-4 sm:px-8">
      <div className="flex min-w-0 flex-col gap-0.5">
        <h2 className="truncate text-base font-semibold">{nameOf(scope.clusterId)}</h2>
        <p className="text-sm text-muted">
          {scope.namespace ? (
            <>
              Namespace <span className="font-mono text-[13px] text-fg">{scope.namespace}</span>
            </>
          ) : (
            "All namespaces"
          )}
          <span className="text-subtle"> · </span>
          {ranAt ? <TimeAgo value={ranAt} /> : running ? "Running now" : "Not finished"}
        </p>
      </div>
      <div className="ml-auto flex items-center gap-2">
        {shareId && <ShareReport key={shareId} investigationId={shareId} />}
        <button type="button" onClick={onRerun} disabled={running} className={secondaryButton}>
          <RefreshIcon width={15} height={15} />
          Re-run
        </button>
      </div>
    </div>
  );
}

/** The alerts an investigation was started for, and those that joined it. */
function AnsweredAlerts({ investigationId }: { investigationId: string }) {
  const alerts = useQuery({ queryKey: ["alerts", investigationId], queryFn: () => api.alerts(investigationId) });
  const shown = alerts.data?.slice(0, 3) ?? [];
  if (shown.length === 0) return null;
  const more = (alerts.data?.length ?? 0) - shown.length;
  return (
    <div className="flex flex-col gap-1.5 bg-bg px-6 py-4 text-sm sm:px-8 print:hidden">
      <h3 className="font-medium">Answers {alerts.data?.length === 1 ? "an Alert" : "These Alerts"}</h3>
      <ul className="flex flex-col gap-1 text-muted">
        {shown.map((alert) => (
          <li key={alert.id} className="break-words">
            <span className="text-fg">{alert.title}</span> from {alert.source} · <TimeAgo value={alert.first_seen} />
            {alert.status === "resolved" ? " · resolved" : ""}
          </li>
        ))}
        {more > 0 && <li className="text-subtle">and {more} more</li>}
      </ul>
    </div>
  );
}

/** Stands in for a shared investigation while it loads. */
function ResultSkeleton() {
  return (
    <div role="status" aria-label="Loading investigation" className="flex flex-1 flex-col gap-px">
      <div className="flex flex-col gap-2 bg-bg px-6 py-5 sm:px-8">
        <Skeleton className="h-5 w-44" />
        <Skeleton className="h-4 w-64 max-w-full" />
      </div>
      {[0, 1, 2].map((row) => (
        <div key={row} className="flex flex-col gap-2.5 bg-bg px-6 py-5 sm:px-8">
          <Skeleton className="h-4 w-48 max-w-full" />
          <Skeleton className="h-4 w-10/12" />
        </div>
      ))}
      <div className="flex-1 bg-bg" />
    </div>
  );
}

/** Live steps while running; a one-line summary (expandable) once finished. */
function Steps({ events, status }: { events: ProgressEvent[]; status: InvestigationStatus }) {
  const [expanded, setExpanded] = useState(false);
  const finished = status === "completed" || status === "failed";
  if (!finished || expanded) {
    return (
      <div className="bg-bg p-6 sm:p-8">
        <ProgressTimeline events={events} status={status} />
        {finished && (
          <button
            type="button"
            onClick={() => setExpanded(false)}
            className="mt-4 text-sm text-subtle transition-colors hover:text-accent"
          >
            Hide Steps
          </button>
        )}
      </div>
    );
  }
  return (
    <div className="flex items-center justify-between gap-4 bg-bg px-6 py-4 sm:px-8">
      <span className="flex items-center gap-2 text-sm text-muted">
        <Dot tone={status === "failed" ? "critical" : "healthy"} label={status === "failed" ? "Failed" : "Finished"} />
        {status === "failed" ? "Investigation failed" : "Investigation finished"}
      </span>
      <button
        type="button"
        onClick={() => setExpanded(true)}
        className="text-sm text-subtle transition-colors hover:text-accent"
      >
        Show Steps
      </button>
    </div>
  );
}

/** Nothing open yet: what Cluster Doctor does, and where a scan is worth starting right now. */
function Welcome({
  loading,
  cluster,
  running,
  onScan,
}: {
  loading: boolean;
  cluster: Cluster | null;
  running: boolean;
  onScan: (namespace: string) => void;
}) {
  if (!loading && !cluster) return <NoCluster className="flex-1 bg-bg" />;
  return (
    <div className="flex flex-1 flex-col items-start gap-8 bg-bg px-6 py-8 sm:px-8">
      <div className="flex flex-col gap-2">
        <h2 className="text-xl font-semibold tracking-tight">No Investigation Open</h2>
        <p className="max-w-lg text-muted">
          Pick a namespace and investigate. KubeiQ checks pods, workloads, services, nodes and
          warning events, and returns each problem as one root cause with the exact commands to
          fix it
        </p>
      </div>
      {cluster ? (
        <SuggestedScopes cluster={cluster} running={running} onScan={onScan} />
      ) : (
        <SkeletonRows rows={3} className="w-full max-w-lg" />
      )}
      <p className="text-sm text-subtle">Or open an earlier investigation from the list</p>
    </div>
  );
}

const CHECKED_LABELS: [key: string, singular: string, plural: string][] = [
  ["pods", "pod", "pods"],
  ["workloads", "workload", "workloads"],
  ["services", "service", "services"],
  ["nodes", "node", "nodes"],
  ["events", "warning event", "warning events"],
];

/** What was looked at. A kind that could not be read is left out: "0 pods" would say there are none. */
function checkedSummary({ checked, gaps }: Report): string[] {
  return CHECKED_LABELS.filter(([key]) => key in (checked ?? {}) && !gaps.some((g) => g.collector === key)).map(
    ([key, one, many]) => `${checked[key]} ${checked[key] === 1 ? one : many}`,
  );
}

function Results({ investigation, focus }: { investigation: Investigation; focus: string | null }) {
  const report = investigation.report;
  if (investigation.status === "failed") {
    return (
      <div className="bg-bg p-6 sm:p-8">
        <p className="text-danger">{investigation.error}</p>
      </div>
    );
  }
  if (!report) return null;

  const scope = report.namespace ? `namespace ${report.namespace}` : "all namespaces";
  const checked = checkedSummary(report);
  const unread = report.gaps.filter((g) => g.collector === "logs" || CHECKED_LABELS.some(([key]) => key === g.collector));
  const missing = unread.length > 0 && (
    <p role="status" className="rounded-lg bg-warning-soft px-4 py-3 text-left text-sm text-fg">
      Could not read {unread.map((g) => g.collector).join(", ")}, so problems may be missing here. {unread[0].error}
    </p>
  );

  if (report.diagnoses.length === 0) {
    const well = report.healthy;
    return (
      <div className="flex flex-col items-center bg-bg px-6 py-16 text-center">
        <span className="flex items-center gap-2 text-sm text-muted">
          <Dot tone={well ? "healthy" : "warning"} /> {well ? "Healthy" : "Not Fully Checked"}
        </span>
        <h2 className="mt-4 text-2xl font-semibold">No Issues Found</h2>
        <p className="mt-2 max-w-lg text-muted">
          {checked.length > 0 && `Checked ${checked.join(", ")} in ${scope}. `}
          {well ? "Everything is running as expected" : "This does not mean that all is well"}
        </p>
        {missing && <div className="mt-6 max-w-lg">{missing}</div>}
      </div>
    );
  }

  const count = report.diagnoses.length;
  return (
    <>
      <div className="flex flex-wrap items-baseline justify-between gap-2 bg-bg px-6 py-5 sm:px-8">
        <h2 className="text-lg font-semibold">
          {count} issue{count === 1 ? "" : "s"} found
        </h2>
        {checked.length > 0 && (
          <span className="text-sm text-subtle">
            Checked {checked.slice(0, 3).join(", ")} in {scope}
          </span>
        )}
      </div>
      {missing && <div className="bg-bg px-6 pb-5 sm:px-8">{missing}</div>}
      <Issues
        key={investigation.id}
        investigationId={investigation.id}
        report={report}
        memory={investigation.memory}
        runbooks={investigation.runbooks}
        focus={focus}
      />
    </>
  );
}

/** The issue list with the Ask KubeiQ popup; the popup follows the issue opened last. */
function Issues({
  investigationId,
  report,
  memory,
  runbooks,
  focus,
}: {
  investigationId: string;
  report: Report;
  memory: Record<string, Recall>;
  runbooks?: Record<string, RunbookShown[]>;
  focus: string | null;
}) {
  const [asking, setAsking] = useState(() => initialIncident(report.diagnoses, focus));
  const [chatOpen, setChatOpen] = useState(false);
  return (
    <>
      <IncidentList
        investigationId={investigationId}
        diagnoses={report.diagnoses}
        memory={memory}
        runbooks={runbooks}
        clusterId={report.cluster_id}
        focus={focus}
        onOpen={setAsking}
        onAsk={(incidentId) => {
          setAsking(incidentId);
          setChatOpen(true);
        }}
      />
      {asking && (
        <AskKubeiQ
          investigationId={investigationId}
          clusterId={report.cluster_id}
          diagnoses={report.diagnoses}
          incidentId={asking}
          onPick={setAsking}
          open={chatOpen}
          onOpenChange={setChatOpen}
        />
      )}
    </>
  );
}
