"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { CheckIcon } from "@/components/icons";
import { Logo } from "@/components/logo";
import { AddCluster } from "@/components/settings/add-cluster";
import { Field, input, primaryButton } from "@/components/settings/fields";
import { ErrorState, Skeleton, SkeletonRows } from "@/components/states";
import { ThemeToggle } from "@/components/theme-toggle";
import { useToast } from "@/components/toast";
import { Dot } from "@/components/ui";
import { api, atLimit, type Cluster, type Project } from "@/lib/api";

/**
 * First sign-in of an admin: create the project, then add the clusters KubeiQ should work with
 * (ADR 0012). Reloading resumes at the right step.
 */
export function Welcome() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const project = projects.data?.[0];
  const step = project ? 2 : 1;
  const signOut = useMutation({
    mutationFn: api.logout,
    onSettled: () => {
      queryClient.clear();
      router.replace("/login");
    },
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto bg-bg">
      <header className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 px-4 py-5 sm:px-6">
        <Logo />
        <div className="flex items-center gap-4">
          <ol className="flex items-center gap-3 text-sm" aria-label="Setup steps">
            <StepDot n={1} label="Project" state={step === 1 ? "current" : "done"} />
            <li aria-hidden="true" className="h-px w-8 bg-border" />
            <StepDot n={2} label="Clusters" state={step === 2 ? "current" : "todo"} />
          </ol>
          <span className="flex items-center gap-1 border-l border-border pl-3">
            <ThemeToggle />
            <button
              type="button"
              onClick={() => signOut.mutate()}
              disabled={signOut.isPending}
              className="rounded-md px-2 py-1.5 text-sm font-medium text-muted transition-colors hover:bg-surface-2 hover:text-fg"
            >
              Sign Out
            </button>
          </span>
        </div>
      </header>
      <main className="mx-auto flex w-full max-w-[720px] flex-col gap-8 px-4 pb-16 pt-6 sm:px-6">
        {projects.isPending ? (
          <WelcomeSkeleton />
        ) : projects.isError ? (
          // Never fall through to Create Project: a project may already exist.
          <ErrorState title="Your setup did not load" error={projects.error} onRetry={() => projects.refetch()} />
        ) : project ? (
          <AddClusters project={project} />
        ) : (
          <CreateProject />
        )}
      </main>
    </div>
  );
}

function WelcomeSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="flex flex-col gap-8">
      <div className="flex flex-col gap-3">
        <Skeleton className="h-7 w-64" />
        <Skeleton className="h-4 w-full max-w-[520px]" />
      </div>
      <div className="flex flex-col gap-5 rounded-2xl border border-border bg-surface p-5 sm:p-6">
        <Skeleton className="h-4 w-28" />
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-9 w-36" />
      </div>
    </div>
  );
}

function StepDot({ n, label, state }: { n: number; label: string; state: "done" | "current" | "todo" }) {
  return (
    <li className="flex items-center gap-2" aria-current={state === "current" ? "step" : undefined}>
      <span
        className={`flex h-6 w-6 items-center justify-center rounded-full text-xs font-semibold ${
          state === "todo" ? "bg-surface-2 text-muted" : "bg-accent text-accent-ink"
        }`}
      >
        {state === "done" ? <CheckIcon width={14} height={14} aria-label="Done" /> : n}
      </span>
      <span className={state === "todo" ? "text-muted" : "text-fg"}>{label}</span>
    </li>
  );
}

function Heading({ title, text }: { title: string; text: string }) {
  return (
    <div className="flex flex-col gap-2">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <p className="text-[15px] text-muted">{text}</p>
    </div>
  );
}

function CreateProject() {
  const queryClient = useQueryClient();
  const toast = useToast();
  // A name that works as it is, so the first step is one click; it can be renamed in Settings.
  const [name, setName] = useState("My Project");
  const [description, setDescription] = useState("");
  const create = useMutation({
    mutationFn: () =>
      api.createProject({ name: name.trim(), description: description.trim() || null, scopes: [], members: [] }),
    onSuccess: (project) => {
      toast(`${project.name} created`);
      queryClient.invalidateQueries({ queryKey: ["projects"] });
      queryClient.invalidateQueries({ queryKey: ["plan"] });
      queryClient.invalidateQueries({ queryKey: ["me"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) create.mutate();
  };

  return (
    <>
      <Heading
        title="Welcome to KubeiQ"
        text="Start with a project. It holds the clusters KubeiQ works with, and later the people who can use them. Keep the name or change it; you can rename it any time."
      />
      <form onSubmit={submit} className="flex flex-col gap-5 rounded-2xl border border-border bg-surface p-5 sm:p-6">
        <Field label="Project Name" hint="For example the team or the environment: Platform, Payments, Production">
          <input
            className={input}
            value={name}
            onChange={(e) => setName(e.target.value)}
            onFocus={(e) => e.target.select()}
            placeholder="My Project"
            maxLength={80}
          />
        </Field>
        <Field label="Description" hint="Optional">
          <input
            className={input}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Clusters the platform team runs"
            maxLength={200}
          />
        </Field>
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" autoFocus className={primaryButton} disabled={create.isPending || !name.trim()}>
            {create.isPending ? "Creating" : "Create Project"}
          </button>
          {create.error && <span className="text-sm text-danger">{(create.error as Error).message}</span>}
        </div>
      </form>
    </>
  );
}

function AddClusters({ project }: { project: Project }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const all = useQuery({ queryKey: ["clusters", "all"], queryFn: api.allClusters });
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const gke = useQuery({ queryKey: ["settings", "gke"], queryFn: api.gke });
  const inProject = new Set(project.scopes.map((s) => s.cluster_id));
  const max = plan.data ? plan.data.clusters.max : 3;
  const used = plan.data?.clusters.used ?? inProject.size;
  const full = atLimit({ used, max });

  const save = useMutation({
    mutationFn: (ids: string[]) =>
      api.updateProject(project.id, {
        name: project.name,
        description: project.description,
        members: project.members,
        // Keep namespace limits already set for clusters that stay.
        scopes: ids.map((id) => project.scopes.find((s) => s.cluster_id === id) ?? { cluster_id: id, namespaces: [] }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["projects"] });
      queryClient.invalidateQueries({ queryKey: ["plan"] });
      queryClient.invalidateQueries({ queryKey: ["clusters"] });
    },
  });
  const toggle = (id: string) =>
    save.mutate(inProject.has(id) ? [...inProject].filter((x) => x !== id) : [...inProject, id]);

  // A pasted kubeconfig goes straight into the project, as far as the plan allows. (The connect
  // command already adds its cluster on the server, so read the project again first.)
  const addKubeconfig = async (name?: string) => {
    const [fresh, projects] = await Promise.all([
      queryClient.fetchQuery({ queryKey: ["clusters", "all"], queryFn: api.allClusters }),
      queryClient.fetchQuery({ queryKey: ["projects"], queryFn: api.projects }),
    ]);
    const current = new Set(
      (projects.find((p) => p.id === project.id) ?? project).scopes.map((s) => s.cluster_id),
    );
    const added = fresh.map((c) => c.id).filter((id) => id.startsWith(`upload:${name}/`) && !current.has(id));
    const room = max === null ? added.length : Math.max(0, max - current.size);
    if (added.length && room) save.mutate([...current, ...added.slice(0, room)]);
  };

  return (
    <>
      <Heading
        title={`Add Clusters to ${project.name}`}
        text="Pick the clusters KubeiQ should work with, or connect a new one. You can change this any time in Settings."
      />

      <section className="flex flex-col gap-4 rounded-2xl border border-border bg-surface p-5 sm:p-6">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-sm font-medium">Connected Clusters</h2>
          {plan.data && (
            <span className={`text-sm tabular-nums ${full ? "text-warning" : "text-muted"}`}>
              {max === null ? `${used} ${used === 1 ? "cluster" : "clusters"}` : `${used} of ${max} clusters on the ${plan.data.plan} plan`}
            </span>
          )}
        </div>
        {all.isPending ? (
          <SkeletonRows rows={3} />
        ) : all.isError ? (
          <ErrorState title="Your clusters did not load" error={all.error} onRetry={() => all.refetch()} className="!py-6" />
        ) : (all.data ?? []).length === 0 ? (
          <p className="text-sm text-muted">No clusters connected yet. Connect one below.</p>
        ) : (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {all.data?.map((cluster) => (
              <ClusterChoice
                key={cluster.id}
                cluster={cluster}
                checked={inProject.has(cluster.id)}
                disabled={save.isPending || (!inProject.has(cluster.id) && full)}
                onToggle={() => toggle(cluster.id)}
              />
            ))}
          </ul>
        )}
        {save.error && <p className="text-sm text-danger">{(save.error as Error).message}</p>}
        {full && (
          <p className="text-[13px] text-subtle">
            The {plan.data?.plan} plan includes {max} clusters. Remove one to pick another
            {plan.data?.waitlist_url ? (
              <>
                , or{" "}
                <a href={plan.data.waitlist_url} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                  join the waitlist
                </a>{" "}
                for more.
              </>
            ) : (
              "."
            )}
          </p>
        )}
      </section>

      <section className="rounded-2xl border border-border bg-surface p-5 sm:p-6">
        <AddCluster
          title="Connect a New Cluster"
          gkeAvailable={Boolean(gke.data?.identity.email && !gke.data.identity.error)}
          onAdded={addKubeconfig}
        />
      </section>

      <div className="flex flex-wrap items-center gap-4">
        <button type="button" className={primaryButton} onClick={() => router.replace("/")}>
          {inProject.size ? "Open KubeiQ" : "Skip for Now"}
        </button>
        {!inProject.size && (
          <span className="text-sm text-muted">KubeiQ shows clusters once they are in the project</span>
        )}
      </div>
    </>
  );
}

function ClusterChoice({
  cluster,
  checked,
  disabled,
  onToggle,
}: {
  cluster: Cluster;
  checked: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  const { status } = cluster;
  return (
    <li>
      <label className={`flex items-center gap-3 px-4 py-3 ${disabled ? "opacity-60" : "cursor-pointer hover:bg-surface"}`}>
        <input type="checkbox" checked={checked} disabled={disabled} onChange={onToggle} className="h-4 w-4 accent-[var(--accent)]" />
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="truncate text-sm font-medium">{cluster.name}</span>
          <span className="truncate text-xs text-subtle">{SOURCE[cluster.method] ?? cluster.method}</span>
        </span>
        <span className="flex shrink-0 items-center gap-2 text-xs text-subtle">
          <Dot tone={!status ? "info" : status.reachable ? "healthy" : "critical"} />
          {!status ? "Checking" : status.reachable ? `Kubernetes ${status.version}` : "Unreachable"}
        </span>
      </label>
    </li>
  );
}

const SOURCE: Record<string, string> = {
  kubeconfig: "Server kubeconfig",
  upload: "Added kubeconfig",
  gke: "Google Cloud",
  "in-cluster": "The cluster KubeiQ runs in",
};
