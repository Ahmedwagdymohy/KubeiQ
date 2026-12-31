"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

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
import { primaryButton } from "@/components/settings/fields";
import { useScopedClusters } from "@/components/shell/status-bar";
import { PageHeader, PreviewNote, SectionNav, Spinner, TabNav, TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { goToHash, useHash } from "@/hooks/use-hash";
import { api, type SecurityFinding } from "@/lib/api";

type View = "overview" | "findings" | "vulnerabilities" | "accepted" | "compliance" | "network" | "runtime" | "ai" | "supply" | "policies" | "manifests";
type Section = { id: View; label: string; untried?: string };

/**
 * Five tabs, all but the first with sections. The view is in the address by its own name
 * (#vulnerabilities), never by its tab's, so links stay the same when a view moves to another tab.
 */
const TABS: { id: string; label: string; sections: Section[] }[] = [
  { id: "overview", label: "Overview", sections: [{ id: "overview", label: "Overview" }] },
  {
    id: "risks",
    label: "Risks",
    sections: [
      { id: "findings", label: "Findings" },
      { id: "vulnerabilities", label: "Vulnerabilities" },
      { id: "accepted", label: "Accepted" },
    ],
  },
  {
    id: "compliance",
    label: "Compliance",
    sections: [
      { id: "compliance", label: "Frameworks" },
      { id: "policies", label: "Policies", untried: "on a cluster with Kyverno or Gatekeeper" },
    ],
  },
  {
    id: "workloads",
    label: "Workloads",
    sections: [
      { id: "network", label: "Network", untried: "on a cluster with Calico, Cilium or Istio" },
      { id: "runtime", label: "Runtime", untried: "with Falco on a real cluster" },
      { id: "ai", label: "AI Workloads", untried: "on a cluster that runs kagent, KServe or a GPU operator" },
    ],
  },
  {
    id: "supply-chain",
    label: "Supply Chain",
    sections: [
      { id: "supply", label: "Images", untried: "with signed images in a real registry" },
      { id: "manifests", label: "Manifests" },
    ],
  },
];

// Links to what is new open a list that shows only that.
const NEW: Record<string, View> = { new: "findings", "new-vulnerabilities": "vulnerabilities" };
// These need no scan: files come from the user, runtime alerts from Falco.
const ALWAYS: View[] = ["overview", "runtime", "supply", "policies", "ai", "manifests"];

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
  const available = ({ id }: Section) => (Boolean(done) || ALWAYS.includes(id)) && (id !== "runtime" || somewhere("investigate", cluster));
  const tabs = TABS.map((t) => ({ ...t, sections: t.sections.filter(available) })).filter((t) => t.sections.length > 0);
  const onlyNew = hash in NEW;
  const wanted = NEW[hash] ?? hash; // in the address, so it can be shared
  const tab = tabs.find((t) => t.sections.some((s) => s.id === wanted)) ?? tabs[0];
  const section = tab.sections.find((s) => s.id === wanted) ?? tab.sections[0];
  const view = section.id;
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
      for (const key of ["security-overview", "security-findings", "security-vulnerabilities", "security-controls", "security-network", "security-nodes", "security-runtime", "security-fixes", "security-acceptances"]) {
        void queryClient.invalidateQueries({ queryKey: [key, cluster] });
      }
    }
    finished.current = done.id;
  }, [done, cluster, queryClient]);

  const canScan = status.data?.can_scan ?? false;
  const missing = (status.data?.tools ?? []).filter((t) => !t.installed);

  return (
    <div className="flex flex-col gap-6 p-4 sm:p-6">
      <PageHeader
        title="Cluster Security"
        subline={
          done && (
            <>
              Scanned <TimeAgo value={done.finished_at ?? done.started_at} /> {done.trigger === "schedule" ? "on schedule" : `by ${done.started_by}`}
            </>
          )
        }
      >
        {canScan && (
          <button
            type="button"
            onClick={() => start.mutate()}
            disabled={running || start.isPending}
            className={primaryButton}
          >
            {running ? "Scanning" : done ? "Scan Again" : "Scan Cluster"}
          </button>
        )}
      </PageHeader>

      {status.data && cluster && <ScheduleLine key={`schedule-${cluster}`} cluster={cluster} name={current?.name ?? cluster} status={status.data} />}

      {running && latest && (
        <p className="flex items-center gap-2 rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          <Spinner /> {latest.step ?? "Scanning"}
        </p>
      )}
      {start.error && <p className="text-sm text-danger">{start.error.message}</p>}
      {latest?.status === "failed" && <p className="rounded-lg bg-danger-soft px-4 py-3 text-sm text-danger">The last scan failed: {latest.error}</p>}
      {status.error && <p className="text-sm text-danger">{status.error.message}</p>}

      <div className="flex flex-col gap-3">
        <TabNav label="Security views" active={tab.id} items={tabs.map((t) => ({ id: t.id, label: t.label, href: `#${t.sections[0].id}` }))} />
        {/* Before a scan a tab can have one section left; its name still says what is shown. */}
        {tab.id !== "overview" && <SectionNav label={tab.label} active={view} items={tab.sections.map(({ id, label }) => ({ id, label, href: `#${id}` }))} />}
        {section.untried && <PreviewNote untried={section.untried} />}
      </div>

      {view === "manifests" && <ManifestsView />}
      {view === "runtime" && cluster && <RuntimeView key={cluster} cluster={cluster} />}
      {view === "supply" && cluster && <SupplyView key={cluster} cluster={cluster} />}
      {view === "policies" && cluster && <AdmissionView key={cluster} cluster={cluster} />}
      {view === "ai" && cluster && <AiWorkloadsView key={cluster} cluster={cluster} />}

      {view === "overview" && status.data && !done && !running && (
        <section className="flex max-w-2xl flex-col gap-3 rounded-lg border border-border p-6">
          <h2 className="text-lg font-semibold">Find Security Problems in {current?.name}</h2>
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
          {view === "overview" && <OverviewView cluster={cluster} aiEnabled={Boolean(ai.data?.enabled) && can("investigate", cluster, null)} onOpen={setOpen} onTab={goToHash} />}
          {view === "findings" && <FindingsView key={hash} cluster={cluster} onlyNew={onlyNew} onOpen={setOpen} />}
          {view === "vulnerabilities" && <VulnerabilitiesView key={hash} cluster={cluster} onlyNew={onlyNew} />}
          {view === "accepted" && <AcceptedView cluster={cluster} />}
          {view === "network" && <NetworkView cluster={cluster} />}
          {view === "compliance" && <ComplianceView cluster={cluster} />}
        </>
      )}

      {open && cluster && <FindingPanel cluster={cluster} finding={open} aiEnabled={Boolean(ai.data?.enabled)} onClose={() => setOpen(null)} />}
    </div>
  );
}
