"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { CheckAndAdd, IdentityStep, ScopeCard, useSaveCloud } from "@/components/settings/cloud-parts";
import { connectUrl, Step } from "@/components/settings/cluster-parts";
import { Field, input } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Terminal } from "@/components/ui";
import { api, type CloudCheck, type Cluster, type GkeProject, type GkeSettings } from "@/lib/api";

const VIEWER_ROLE = "roles/container.clusterViewer";

const projectsOf = (settings: GkeSettings | undefined): GkeProject[] =>
  (settings?.projects ?? []).map(({ project_id, internal_ip }) => ({ project_id, internal_ip }));

/** The commands that give KubeiQ's Google identity read access inside one GKE cluster. */
function grantCommands(project: string, location: string, name: string, email: string): string[] {
  return [
    `gcloud container clusters get-credentials ${name} --location ${location} --project ${project}`,
    `curl -fsSL ${connectUrl()} | sh -s -- --google-identity ${email}`,
  ];
}

/** The check, with the commands for what is missing. */
export async function checkProject(project: GkeProject, email = "<service-account>"): Promise<CloudCheck & { project_id: string }> {
  const { project_id, error, clusters } = await api.checkGke(project);
  return {
    project_id,
    error,
    commands: error?.includes(VIEWER_ROLE)
      ? [`gcloud projects add-iam-policy-binding ${project_id} --member=serviceAccount:${email} --role=${VIEWER_ROLE}`]
      : [],
    clusters: clusters.map((c) => ({
      ...c,
      commands: c.reachable && c.can_read === false ? grantCommands(project_id, c.location, c.name, email) : [],
    })),
  };
}

/** A Google Cloud project under "Where clusters come from". */
export function GkeProjectCard({
  project,
  settings,
  clusters,
}: {
  project: GkeSettings["projects"][number];
  settings: GkeSettings;
  clusters: Cluster[];
}) {
  const save = useSaveCloud("gke", api.putGke);
  const { project_id, internal_ip } = project;
  const check = useMutation({
    mutationFn: () => checkProject({ project_id, internal_ip }, settings.identity.email ?? undefined),
  });
  return (
    <ScopeCard
      title={project_id}
      kind={`Google Cloud project${internal_ip ? ", private endpoints" : ""}`}
      what="Project"
      tool="gcloud"
      cloud="Google Cloud"
      error={project.error}
      clusters={clusters}
      check={check}
      removing={save.isPending}
      onRemove={(callbacks) => save.mutate(projectsOf(settings).filter((p) => p.project_id !== project_id), callbacks)}
    />
  );
}

/** Add GKE clusters with the Google identity of the server KubeiQ runs on: no key stored. */
export function GkePanel() {
  const gke = useQuery({ queryKey: ["settings", "gke"], queryFn: api.gke });
  const save = useSaveCloud("gke", api.putGke);
  const toast = useToast();
  const identity = gke.data?.identity;
  const vm = identity?.vm;
  // The VM's project is usually the clusters' project too: start from it.
  const [typed, setTyped] = useState<string | null>(null);
  const projectId = (typed ?? vm?.project_id ?? "").trim();
  const [internalIp, setInternalIp] = useState(false);

  const project = projectId || "<project>";
  const vmProject = vm?.project_id ?? (projectId || "<vm-project>");
  const defaultAccount = Boolean(identity?.email?.endsWith("-compute@developer.gserviceaccount.com"));
  const ready = Boolean(identity?.email && !identity.error) && !defaultAccount;
  const dedicated = `kubeiq@${vmProject}.iam.gserviceaccount.com`;
  const where = `${vm?.name ?? "<vm>"} --zone=${vm?.zone ?? "<zone>"} --project=${vmProject}`;
  const setup = [
    ...(identity?.email === dedicated ? [] : [`gcloud iam service-accounts create kubeiq --display-name=KubeiQ --project=${vmProject}`]),
    `gcloud projects add-iam-policy-binding ${project} --member=serviceAccount:${dedicated} --role=${VIEWER_ROLE}`,
    `gcloud compute instances stop ${where}`,
    `gcloud compute instances set-service-account ${where} --service-account=${dedicated} --scopes=cloud-platform`,
    `gcloud compute instances start ${where}`,
  ];
  const body = { project_id: projectId, internal_ip: internalIp };
  const check = useMutation({ mutationFn: () => checkProject(body, identity?.email ?? dedicated) });

  return (
    <form
      className="flex flex-col gap-6"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate([...projectsOf(gke.data), body], {
          onSuccess: () => {
            setTyped("");
            toast(`Added ${body.project_id}`);
          },
        });
      }}
    >
      <Step n={1} title="Your Project">
        <Field label="Project ID" hint="The Google Cloud project with your GKE clusters. KubeiQ finds every cluster in it, and new ones as they appear">
          <input
            className={input}
            value={typed ?? vm?.project_id ?? ""}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="my-prod-project"
            spellCheck={false}
          />
        </Field>
        <label className="flex items-center gap-2 text-sm text-muted">
          <input type="checkbox" checked={internalIp} onChange={(e) => setInternalIp(e.target.checked)} />
          Use private endpoints (KubeiQ runs in the clusters&apos; VPC)
        </label>
      </Step>

      <IdentityStep
        title="Service Account"
        query={gke}
        ready={ready}
        who={identity?.email ?? null}
        error={identity?.error ?? "This server has no Google identity"}
      >
        {ready ? (
          <p className="text-[13px] text-muted">Nothing to do here: KubeiQ uses this account</p>
        ) : (
          <>
            <p className="text-[13px] text-muted">
              {defaultAccount
                ? "This is the VM's default account, which usually has broad access. Give KubeiQ a dedicated one that can only see clusters:"
                : vm
                  ? "Give this VM a service account that can see the project's clusters:"
                  : "KubeiQ does not seem to run on a Google Cloud VM, which this needs. Otherwise, use Kubeconfig. On a VM, give it a service account:"}
            </p>
            <Terminal commands={setup} />
            <p className="text-[13px] text-subtle">
              Run these from Cloud Shell or your computer, not from this VM: it stops for about a
              minute, and KubeiQ starts again with it.
              {vm ? "" : " Fill in the VM that runs KubeiQ."}
            </p>
          </>
        )}
      </IdentityStep>

      <CheckAndAdd
        what="Project"
        tool="gcloud"
        ready={Boolean(projectId)}
        check={check}
        result={check.data?.project_id === projectId ? check.data : undefined}
        onCheck={() => check.mutate()}
        save={save}
      />
    </form>
  );
}
