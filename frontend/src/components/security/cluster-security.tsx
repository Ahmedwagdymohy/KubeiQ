"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { timeAgo } from "@/components/doctor/history-list";
import { ShieldIcon } from "@/components/icons";
import { AcceptedView } from "@/components/security/accept";
import { AdmissionView } from "@/components/security/admission";
import { AiWorkloadsView } from "@/components/security/ai-workloads";
import { ComplianceView } from "@/components/security/compliance";
import { FindingPanel } from "@/components/security/finding-panel";
import { FindingsView } from "@/components/security/findings";
import { ManifestsView } from "@/components/security/manifests";
import { NetworkView } from "@/components/security/network";
import { RuntimeView } from "@/components/security/runtime";
import { SupplyView } from "@/components/security/supply";
import { ScheduleLine } from "@/components/security/schedule";
import { OverviewView } from "@/components/security/overview";
import { VulnerabilitiesView } from "@/components/security/vulnerabilities";
import { useScopedClusters } from "@/components/shell/status-bar";
import { Preview, Spinner } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { goToHash, useHash } from "@/hooks/use-hash";
import { api, type SecurityFinding } from "@/lib/api";

type Tab = "overview" | "findings" | "vulnerabilities" | "accepted" | "compliance" | "network" | "runtime" | "supply" | "policies" | "ai" | "manifests";
const TABS: [Tab, string][] = [
  ["overview", "Overview"],
  ["findings", "Findings"],
  ["vulnerabilities", "Vulnerabilities"],
  ["accepted", "Accepted"],
  ["compliance", "Compliance"],
  ["network", "Network"],
  ["runtime", "Runtime"],
  ["supply", "Supply chain"],
  ["policies", "Policies"],
  ["ai", "AI workloads"],
  ["manifests", "Manifests"],
];

// New in this release and not yet tried on many clusters.
const PREVIEW = ["supply", "policies", "ai"];

// Links to what is new open a list that shows only that.
const NEW: Record<string, Tab> = { new: "findings", "new-vulnerabilities": "vulnerabilities" };
// These need no scan: files come from the user, runtime alerts from Falco.
const ALWAYS: Tab[] = ["overview", "runtime", "supply", "policies", "ai", "manifests"];

/**
 * Cluster Security: Trivy and Kubescape scan the cluster in scope through a read-only window
 * (ADR 0016); their results are merged, ranked by risk and explained, with fixes written by AI.
 */
export function ClusterSecurity() {
  const { current } = useScopedClusters();
  const { can, somewhere } = useAccess();
  const cluster = current?.id ?? null;
  const queryClient = useQueryClient();
  const hash = useHash().slice(1);
  const [open, setOpen] = useState<SecurityFinding | null>(null);
  const ai = useQuery({ queryKey: ["ai-status"], queryFn: api.aiStatus, staleTime: 60_000 });
  const status = useQuery({
    queryKey: ["security-status", cluster],
    queryFn: () => api.securityStatus(cluster!),
    enabled: Boolean(cluster),
    refetchInterval: (q) => (q.state.data?.latest?.status === "running" ? 2000 : false),
  });
  const latest = status.data?.latest ?? null;
  const done = status.data?.last_completed ?? null;
  const tabs = TABS.filter(([key]) => (done || ALWAYS.includes(key)) && (key !== "runtime" || somewhere("investigate", cluster)));
  const onlyNew = hash in NEW;
  const tab = tabs.find(([key]) => key === (NEW[hash] ?? hash))?.[0] ?? "overview"; // in the address, so it can be shared
  const nav = useRef<HTMLElement>(null);
  // On a narrow screen the row of tabs scrolls: the current one has to be in it.
  useEffect(() => {
    nav.current?.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [tab, done]);
  const running = latest?.status === "running";
  const start = useMutation({
    mutationFn: () => api.startSecurityScan(cluster!),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["security-status", cluster] }),
  });

  // When a scan finishes, everything shown comes from it.
  const finished = useRef<string | null>(null);
  useEffect(() => {
    if (!done || finished.current === done.id) return;
    if (finished.current !== null) {
      for (const key of ["security-overview", "security-findings", "security-vulnerabilities", "security-controls", "security-network", "security-policies", "security-nodes", "security-runtime", "security-fixes", "security-acceptances"]) {
        void queryClient.invalidateQueries({ queryKey: [key, cluster] });
      }
    }
    finished.current = done.id;
  }, [done, cluster, queryClient]);

  const canScan = status.data?.can_scan ?? false;
  const missing = (status.data?.tools ?? []).filter((t) => !t.installed);

  return (
    <div className="flex flex-col gap-6 p-4 sm:p-6">
      <div className="flex flex-wrap items-center gap-3">
        <div className="mr-auto flex flex-col gap-0.5">
          <h1 className="text-2xl font-semibold tracking-tight">Cluster Security</h1>
          {done && (
            <span className="text-sm text-muted">
              Scanned {timeAgo(done.finished_at ?? done.started_at)} {done.trigger === "schedule" ? "on schedule" : `by ${done.started_by}`}
            </span>
          )}
        </div>
        {canScan && (
          <button
            type="button"
            onClick={() => start.mutate()}
            disabled={running || start.isPending}
            className="flex h-9 items-center gap-2 rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink transition-colors hover:bg-accent-strong disabled:opacity-60"
          >
            {running ? "Scanning" : done ? "Scan Again" : "Scan Cluster"}
          </button>
        )}
      </div>

      {status.data && cluster && <ScheduleLine key={`schedule-${cluster}`} cluster={cluster} name={current?.name ?? cluster} status={status.data} />}

      {running && latest && (
        <p className="flex items-center gap-2 rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          <Spinner /> {latest.step ?? "Scanning"}
        </p>
      )}
      {start.error && <p className="text-sm text-danger">{start.error.message}</p>}
      {latest?.status === "failed" && <p className="rounded-lg bg-danger-soft px-4 py-3 text-sm text-danger">The last scan failed: {latest.error}</p>}
      {status.error && <p className="text-sm text-danger">{status.error.message}</p>}

      <nav ref={nav} className="flex gap-1 overflow-x-auto border-b border-border" aria-label="Security views">
        {tabs.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => goToHash(key)}
            aria-current={tab === key ? "page" : undefined}
            className={`shrink-0 border-b-2 px-3 py-2 text-sm font-medium transition-colors ${
              tab === key ? "border-accent text-fg" : "border-transparent text-muted hover:text-fg"
            }`}
          >
            {label}
            {PREVIEW.includes(key) && <Preview className="ml-1.5" />}
          </button>
        ))}
      </nav>

      {tab === "manifests" && <ManifestsView />}
      {tab === "runtime" && cluster && <RuntimeView key={cluster} cluster={cluster} />}
      {tab === "supply" && cluster && <SupplyView key={cluster} cluster={cluster} />}
      {tab === "policies" && cluster && <AdmissionView key={cluster} cluster={cluster} />}
      {tab === "ai" && cluster && <AiWorkloadsView key={cluster} cluster={cluster} />}

      {tab === "overview" && status.data && !done && !running && (
        <section className="flex max-w-2xl flex-col gap-3 rounded-lg border border-border p-6">
          <ShieldIcon width={28} height={28} className="text-accent" />
          <h2 className="text-lg font-semibold">Find security problems in {current?.name}</h2>
          <p className="text-sm leading-relaxed text-muted">
            Trivy checks each workload&apos;s images for known vulnerabilities and its settings for risky defaults. Kubescape checks the
            cluster against the NSA-CISA, MITRE ATT&amp;CK and CIS frameworks. KubeiQ merges what both find, ranks it by real risk and
            writes fixes with AI. Scanners only read: KubeiQ blocks every change and every Secret.
          </p>
          {missing.length > 0 && (
            <p className="text-sm text-subtle">
              The first scan installs {missing.map((t) => `${t.name === "trivy" ? "Trivy" : "Kubescape"} ${t.version}`).join(" and ")} (about
              160 MB, each download checked against the checksum pinned in KubeiQ) and Trivy&apos;s vulnerability database. Scanning images also downloads their layers.
            </p>
          )}
          {!canScan && <p className="text-sm text-subtle">Ask an admin, or someone who may investigate the whole cluster, to run the first scan.</p>}
        </section>
      )}

      {done && cluster && (
        <>
          {tab === "overview" && <OverviewView cluster={cluster} aiEnabled={Boolean(ai.data?.enabled) && can("investigate", cluster, null)} onOpen={setOpen} onTab={goToHash} />}
          {tab === "findings" && <FindingsView key={hash} cluster={cluster} onlyNew={onlyNew} onOpen={setOpen} />}
          {tab === "vulnerabilities" && <VulnerabilitiesView key={hash} cluster={cluster} onlyNew={onlyNew} />}
          {tab === "accepted" && <AcceptedView cluster={cluster} />}
          {tab === "network" && <NetworkView cluster={cluster} />}
          {tab === "compliance" && <ComplianceView cluster={cluster} />}
        </>
      )}

      {open && cluster && <FindingPanel cluster={cluster} finding={open} aiEnabled={Boolean(ai.data?.enabled)} onClose={() => setOpen(null)} />}
    </div>
  );
}
