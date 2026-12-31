"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { AksPanel, AksSubscriptionCard } from "@/components/settings/aks-connect";
import { EksPanel, EksRegionCard } from "@/components/settings/eks-connect";
import { CheckResult } from "@/components/settings/cloud-parts";
import { secondaryButton } from "@/components/settings/fields";
import { checkProject, GkePanel, GkeProjectCard } from "@/components/settings/gke-connect";
import { SkeletonRows } from "@/components/states";
import { Preview } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type CloudCheck, type Cluster, type EksScope } from "@/lib/api";

type Cloud = "gke" | "eks" | "aks";

const CLOUDS: { id: Cloud; label: string }[] = [
  { id: "gke", label: "Google Cloud" },
  { id: "eks", label: "AWS" },
  { id: "aks", label: "Azure" },
];

/** The words for this way to connect, the same in Settings and on /welcome. */
export const CLOUD_METHOD = {
  title: "Cloud Identity",
  text: "GKE, EKS and AKS clusters found with this server's cloud identity. No key to add or store",
};

/** What KubeiQ reads from each cloud, and in which one this server runs (it has an identity). */
export function useClouds() {
  // KubeiQ Cloud runs on our machines: their cloud identity is not the customer's to use.
  const enabled = !useMe().data?.hosted;
  const gke = useQuery({ queryKey: ["settings", "gke"], queryFn: api.gke, enabled });
  const eks = useQuery({ queryKey: ["settings", "eks"], queryFn: api.eks, enabled });
  const aks = useQuery({ queryKey: ["settings", "aks"], queryFn: api.aks, enabled });
  const known: Cloud | null =
    gke.data?.identity.email && !gke.data.identity.error
      ? "gke"
      : eks.data?.identity.role_arn
        ? "eks"
        : aks.data?.identity.principal_id
          ? "aks"
          : null;
  // On a machine of a cloud that only lacks an identity, that cloud is still the one to open.
  const machine: Cloud | null = gke.data?.identity.vm
    ? "gke"
    : eks.data?.identity.commands.length
      ? "eks"
      : aks.data?.identity.subscription_id
        ? "aks"
        : null;
  const pending = enabled && (gke.isPending || eks.isPending || aks.isPending);
  return { gke, eks, aks, here: known ?? machine, available: known !== null, pending };
}

/** Add clusters of a cloud: opens on the one this server runs in. */
export function CloudPanel() {
  const { here, pending } = useClouds();
  const [chosen, setChosen] = useState<Cloud | null>(null);
  const cloud = chosen ?? here ?? (pending ? null : "gke");
  return (
    <div className="flex flex-col gap-6 rounded-lg border border-border bg-bg p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div role="tablist" aria-label="Cloud" className="flex flex-wrap gap-1.5">
          {CLOUDS.map((c) => (
            <button
              key={c.id}
              type="button"
              role="tab"
              aria-selected={c.id === cloud}
              onClick={() => setChosen(c.id)}
              className={`h-8 rounded-lg px-3 text-sm transition-colors ${
                c.id === cloud ? "bg-surface-2 font-medium text-fg" : "text-muted hover:text-fg"
              }`}
            >
              {c.label}
            </button>
          ))}
        </div>
        {(cloud === "eks" || cloud === "aks") && <Preview untried={`with a real ${cloud === "eks" ? "AWS" : "Azure"} account`} />}
      </div>
      {cloud === null && <SkeletonRows rows={4} />}
      {cloud === "gke" && <GkePanel />}
      {cloud === "eks" && <EksPanel />}
      {cloud === "aks" && <AksPanel />}
    </div>
  );
}

/** eks:<account>/<region>/<name>, where the account is the role's, or this server's own. */
function inEksScope(cluster: Cluster, scope: EksScope, own: string | null) {
  const [account, region] = cluster.id.replace(/^eks:/, "").split("/");
  const owner = scope.role_arn?.split(":")[4] ?? own;
  return cluster.method === "eks" && region === scope.region && (!owner || account === owner);
}

/** What one cloud cluster still needs, with the commands for it (Edit, Connection). */
export function CloudAccess({ cluster }: { cluster: Cluster }) {
  const { gke, eks, aks } = useClouds();
  const [place] = cluster.id.slice(cluster.method.length + 1).split("/");
  const run = (): Promise<CloudCheck> | undefined => {
    if (cluster.method === "gke") {
      const project = gke.data?.projects.find((p) => p.project_id === place);
      return project && checkProject(project, gke.data?.identity.email ?? undefined);
    }
    if (cluster.method === "eks") {
      const scope = eks.data?.scopes.find((s) => inEksScope(cluster, s, eks.data.identity.account));
      return scope && api.checkEks({ region: scope.region, role_arn: scope.role_arn });
    }
    const scope = aks.data?.scopes.find((s) => s.subscription_id === place);
    return scope && api.checkAks({ subscription_id: scope.subscription_id, client_id: scope.client_id });
  };
  const check = useMutation({
    mutationFn: async () => {
      const result = await run();
      if (!result) throw new Error("KubeiQ no longer reads the place this cluster is in");
      const name = cluster.context ?? cluster.name;
      return { ...result, clusters: result.clusters.filter((c) => c.name === name) };
    },
  });
  const tool = { gke: "gcloud", eks: "aws", aks: "az" }[cluster.method as Cloud];
  return (
    <div className="flex flex-col gap-3 border-t border-border pt-5">
      <div className="flex flex-col gap-1">
        <span className="text-sm font-medium">Access</span>
        <span className="text-[13px] text-subtle">
          KubeiQ reaches this cluster with the cloud identity of its server; no key is stored. Check Access shows the
          commands for anything that is missing
        </span>
      </div>
      <button
        type="button"
        className={`${secondaryButton} self-start`}
        disabled={check.isPending || !(gke.data && eks.data && aks.data)}
        onClick={() => check.mutate()}
      >
        {check.isPending ? "Checking" : "Check Access"}
      </button>
      {check.error && <p className="text-sm text-danger">{check.error.message}</p>}
      {check.data && <CheckResult result={check.data} what="cloud" tool={tool} />}
    </div>
  );
}

/** A card per project, region and subscription KubeiQ reads clusters from. */
export function cloudCards({ gke, eks, aks }: ReturnType<typeof useClouds>, clusters: Cluster[]) {
  const from = (prefix: string) => clusters.filter((c) => c.id.startsWith(prefix));
  return [
    ...(gke.data?.projects.map((project) => (
      <GkeProjectCard
        key={`gke:${project.project_id}`}
        project={project}
        settings={gke.data}
        clusters={from(`gke:${project.project_id}/`)}
      />
    )) ?? []),
    ...(eks.data?.scopes.map((scope) => (
      <EksRegionCard
        key={`eks:${scope.region} ${scope.role_arn}`}
        scope={scope}
        settings={eks.data}
        clusters={clusters.filter((c) => inEksScope(c, scope, eks.data.identity.account))}
      />
    )) ?? []),
    ...(aks.data?.scopes.map((scope) => (
      <AksSubscriptionCard
        key={`aks:${scope.subscription_id}`}
        scope={scope}
        settings={aks.data}
        clusters={from(`aks:${scope.subscription_id}/`)}
      />
    )) ?? []),
  ];
}
