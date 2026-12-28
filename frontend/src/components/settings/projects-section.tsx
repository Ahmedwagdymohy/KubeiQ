"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, textAction } from "@/components/settings/fields";
import { PlanUsage, Waitlist } from "@/components/settings/plan-usage";
import { useToast } from "@/components/toast";
import { useClusterName } from "@/hooks/use-cluster-name";
import { useRoles } from "@/hooks/use-roles";
import {
  api,
  atLimit,
  type Cluster,
  type Project,
  type ProjectInput,
  type ProjectRole,
  type User,
} from "@/lib/api";

const EMPTY: ProjectInput = { name: "", description: null, scopes: [], members: [] };

export function ProjectsSection() {
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });
  const clusters = useQuery({ queryKey: ["clusters", "all"], queryFn: api.allClusters });
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const atProjectLimit = !!plan.data && atLimit(plan.data.projects);
  // "new" for the add form, a project id while editing, null when closed
  const [editing, setEditing] = useState<string | null>(null);

  const people = (users.data?.users ?? []).filter((u) => u.role !== "admin");

  return (
    <Section
      id="projects"
      title="Projects"
      description="A project holds the clusters KubeiQ works with, and who can use them. Viewers can look and investigate; editors can also make changes when changes are turned on"
      aside={
        plan.data && (
          <div className="flex flex-col gap-5">
            <PlanUsage {...plan.data.projects} plan={plan.data.plan} noun={["project", "projects"]} />
            <PlanUsage {...plan.data.clusters} plan={plan.data.plan} noun={["cluster", "clusters"]} />
          </div>
        )
      }
    >
      <div className="flex flex-col gap-4">
        <QueryState query={projects} rows={4} title="The projects did not load" />
        {projects.data?.map((project) =>
          editing === project.id ? (
            <ProjectForm
              key={project.id}
              project={project}
              clusters={clusters.data ?? []}
              people={people}
              onDone={() => setEditing(null)}
            />
          ) : (
            <ProjectCard
              key={project.id}
              project={project}
              clusters={clusters.data ?? []}
              onEdit={() => setEditing(project.id)}
            />
          ),
        )}
        {projects.data?.length === 0 && editing !== "new" && (
          <p className="text-sm text-muted">No projects yet. KubeiQ works with the clusters you add to a project, so add one to start.</p>
        )}
        {!projects.data ? null : editing === "new" ? (
          <ProjectForm
            clusters={clusters.data ?? []}
            people={people}
            onDone={() => setEditing(null)}
          />
        ) : atProjectLimit ? (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-muted">
              The {plan.data?.plan} plan includes {plan.data?.projects.max} {plan.data?.projects.max === 1 ? "project" : "projects"}. Add clusters to {plan.data?.projects.max === 1 ? "it" : "them"}.
            </p>
            {plan.data && <Waitlist url={plan.data.waitlist_url} emphasis />}
          </div>
        ) : (
          <div>
            <button type="button" className={secondaryButton} onClick={() => setEditing("new")}>
              Add Project
            </button>
          </div>
        )}
      </div>
    </Section>
  );
}

function ProjectCard({
  project,
  clusters,
  onEdit,
}: {
  project: Project;
  clusters: Cluster[];
  onEdit: () => void;
}) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const nameOf = useClusterName();
  const roles = useRoles();
  const clusterName = (id: string) => clusters.find((c) => c.id === id)?.name ?? nameOf(id);
  const remove = useMutation({
    mutationFn: () => api.deleteProject(project.id),
    onError: (e) => toast.error((e as Error).message),
    onSuccess: () => {
      toast(`Deleted ${project.name}`);
      queryClient.invalidateQueries({ queryKey: ["projects"] });
      queryClient.invalidateQueries({ queryKey: ["users"] });
      // Projects decide which clusters KubeiQ works with, and the plan usage.
      queryClient.invalidateQueries({ queryKey: ["clusters"] });
      queryClient.invalidateQueries({ queryKey: ["plan"] });
      queryClient.invalidateQueries({ queryKey: ["me"] });
    },
  });
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-bg px-4 py-3">
      <div className="flex items-start justify-between gap-4">
        <div className="flex flex-col gap-0.5">
          <span className="text-sm font-medium">{project.name}</span>
          {project.description && (
            <span className="text-xs text-muted">{project.description}</span>
          )}
        </div>
        <div className="flex gap-4 text-sm">
          <button type="button" onClick={onEdit} className={textAction}>
            Edit
          </button>
          <button
            type="button"
            disabled={remove.isPending}
            onClick={async () => {
              const clusterCount = project.scopes.length;
              const text = `Its members lose this access${clusterCount ? `, and KubeiQ stops showing its ${clusterCount === 1 ? "cluster" : `${clusterCount} clusters`} until another project holds ${clusterCount === 1 ? "it" : "them"}` : ""}.`;
              if (await confirm({ title: `Delete ${project.name}?`, text, action: "Delete" })) remove.mutate();
            }}
            className={dangerAction}
          >
            Delete
          </button>
        </div>
      </div>
      <div className="grid gap-3 text-sm sm:grid-cols-2">
        <div className="flex flex-col gap-1">
          <span className="text-xs text-subtle">Access</span>
          {project.scopes.length === 0 && <span className="text-muted">No clusters yet</span>}
          {project.scopes.map((scope) => (
            <span key={scope.cluster_id}>
              {clusterName(scope.cluster_id)}
              <span className="text-muted">
                {" · "}
                {scope.namespaces.length ? scope.namespaces.join(", ") : "All namespaces"}
              </span>
            </span>
          ))}
        </div>
        <div className="flex flex-col gap-1">
          <span className="text-xs text-subtle">Members</span>
          {project.members.length + project.group_members.length === 0 && <span className="text-muted">No members yet</span>}
          {project.members.map((m) => (
            <span key={m.user_id}>
              {m.username}
              <span className="text-muted"> · {roles.nameOf(m.role)}</span>
            </span>
          ))}
          {project.group_members.map((m) => (
            <span key={`group ${m.user_id} ${m.role}`}>
              {m.username}
              <span className="text-muted"> · {roles.nameOf(m.role)} through a company group</span>
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}

type ScopeDraft = { cluster_id: string; namespaces: string };

function ProjectForm({
  project,
  clusters,
  people,
  onDone,
}: {
  project?: Project;
  clusters: Cluster[];
  people: User[];
  onDone: () => void;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const initial = project ?? EMPTY;
  const roles = useRoles();
  // Whoever has a custom role keeps it here, also when no more can be given.
  const heldBy = (user: string) => initial.members.find((m) => m.user_id === user)?.role;
  const [name, setName] = useState(initial.name);
  const [description, setDescription] = useState(initial.description ?? "");
  const [scopes, setScopes] = useState<ScopeDraft[]>(
    initial.scopes.map((s) => ({ cluster_id: s.cluster_id, namespaces: s.namespaces.join(", ") })),
  );
  const [members, setMembers] = useState<Record<string, ProjectRole | "">>(
    Object.fromEntries(initial.members.map((m) => [m.user_id, m.role])),
  );

  const save = useMutation({
    mutationFn: () => {
      const body: ProjectInput = {
        name: name.trim(),
        description: description.trim() || null,
        scopes: scopes
          .filter((s) => s.cluster_id)
          .map((s) => ({
            cluster_id: s.cluster_id,
            namespaces: s.namespaces
              .split(",")
              .map((n) => n.trim())
              .filter(Boolean),
          })),
        members: Object.entries(members)
          .filter(([, role]) => role)
          .map(([user_id, role]) => ({ user_id, role: role as ProjectRole })),
      };
      return project ? api.updateProject(project.id, body) : api.createProject(body);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["projects"] });
      queryClient.invalidateQueries({ queryKey: ["users"] });
      // Projects decide which clusters KubeiQ works with, and the plan usage.
      queryClient.invalidateQueries({ queryKey: ["clusters"] });
      queryClient.invalidateQueries({ queryKey: ["plan"] });
      queryClient.invalidateQueries({ queryKey: ["me"] });
      toast(project ? "Project saved" : "Project added");
      onDone();
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const setScope = (index: number, patch: Partial<ScopeDraft>) =>
    setScopes(scopes.map((s, i) => (i === index ? { ...s, ...patch } : s)));
  const unused = clusters.filter((c) => !scopes.some((s) => s.cluster_id === c.id));

  return (
    <form onSubmit={submit} className="flex flex-col gap-5 rounded-lg border border-border bg-bg p-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Name">
          <input
            className={input}
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            minLength={2}
            autoFocus
          />
        </Field>
        <Field label="Description">
          <input
            className={input}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Optional"
          />
        </Field>
      </div>

      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium text-muted">Clusters and namespaces</span>
        {scopes.map((scope, index) => (
          <div key={index} className="grid items-center gap-2 sm:grid-cols-[1fr_1fr_auto]">
            <select
              className={input}
              value={scope.cluster_id}
              onChange={(e) => setScope(index, { cluster_id: e.target.value })}
              aria-label="Cluster"
            >
              <option value="">Choose a cluster</option>
              {clusters
                .filter((c) => c.id === scope.cluster_id || unused.includes(c))
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
            </select>
            <input
              className={input}
              value={scope.namespaces}
              onChange={(e) => setScope(index, { namespaces: e.target.value })}
              placeholder="All namespaces, or e.g. shop, payments"
              aria-label="Namespaces"
            />
            <button
              type="button"
              className={`px-2 ${dangerAction}`}
              onClick={() => setScopes(scopes.filter((_, i) => i !== index))}
            >
              Remove
            </button>
          </div>
        ))}
        {unused.length > 0 && (
          <div>
            <button
              type="button"
              className="text-sm text-accent hover:underline"
              onClick={() => setScopes([...scopes, { cluster_id: "", namespaces: "" }])}
            >
              Add Cluster
            </button>
          </div>
        )}
      </div>

      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium text-muted">Members</span>
        {people.length === 0 && (
          <span className="text-sm text-subtle">
            Add users first. Admins already have access to everything.
          </span>
        )}
        {people.map((user) => (
          <div key={user.id} className="flex items-center justify-between gap-3">
            <span className="text-sm">{user.username}</span>
            <select
              className={`${input} w-40`}
              value={members[user.id] ?? ""}
              onChange={(e) =>
                setMembers({ ...members, [user.id]: e.target.value as ProjectRole | "" })
              }
              aria-label={`Role for ${user.username}`}
            >
              <option value="">No access</option>
              {roles.options(heldBy(user.id)).map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name}
                </option>
              ))}
            </select>
          </div>
        ))}
      </div>

      {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending || !name.trim()}>
          {save.isPending ? "Saving" : project ? "Save Project" : "Add Project"}
        </button>
        <button type="button" className={secondaryButton} onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}
