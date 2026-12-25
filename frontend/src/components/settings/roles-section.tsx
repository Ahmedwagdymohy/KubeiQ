"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { useRoles } from "@/hooks/use-roles";
import { api, type Permission, type PermissionInfo, type ProjectRoleInfo } from "@/lib/api";

/** Settings › Projects: roles between Viewer and Editor (ADR 0036). A licensed feature. */
export function RolesSection() {
  const roles = useRoles();
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  // "new" for the add form, a role id while editing, null when closed
  const [editing, setEditing] = useState<string | null>(null);
  const custom = roles.data?.roles.filter((r) => !r.built_in) ?? [];

  if (roles.data && !roles.data.can_manage && custom.length === 0)
    return (
      <p className="mx-auto max-w-[800px] text-sm text-subtle 2xl:max-w-[1152px]">
        Custom roles are not part of the {plan.data?.plan ?? "current"} plan.{" "}
        <a href="#license" className="font-medium text-accent hover:underline">
          Open License
        </a>
      </p>
    );

  return (
    <Section
      id="roles"
      title="Custom Roles"
      description="Roles between Viewer and Editor. Give them to project members like the built-in ones"
    >
      <div className="flex flex-col gap-4">
        <QueryState query={roles} rows={3} title="The roles did not load" />
        {roles.data && !roles.data.can_manage && (
          <p role="status" className="rounded-lg border border-warning/40 bg-warning-soft px-3 py-2.5 text-sm">
            Your plan no longer includes custom roles. Whoever has one keeps it. Roles cannot be changed or given to more
            people.{" "}
            <a href="#license" className="font-medium text-accent hover:underline">
              Open License
            </a>
          </p>
        )}
        {roles.data &&
          custom.map((role) =>
            editing === role.id ? (
              <RoleForm key={role.id} role={role} permissions={roles.data.permissions} onDone={() => setEditing(null)} />
            ) : (
              <RoleCard
                key={role.id}
                role={role}
                permissions={roles.data.permissions}
                onEdit={roles.data.can_manage ? () => setEditing(role.id) : undefined}
              />
            ),
          )}
        {roles.data?.can_manage && custom.length === 0 && editing !== "new" && (
          <p className="text-sm text-muted">No custom roles yet. Add one for people who should do more than look, and less than everything</p>
        )}
        {roles.data?.can_manage &&
          (editing === "new" ? (
            <RoleForm permissions={roles.data.permissions} onDone={() => setEditing(null)} />
          ) : (
            <div>
              <button type="button" className={secondaryButton} onClick={() => setEditing("new")}>
                Add Role
              </button>
            </div>
          ))}
      </div>
    </Section>
  );
}

/** What a role gives, without what goes without saying: "Restart" already says one may look. */
function summary(role: ProjectRoleInfo, permissions: PermissionInfo[]): string {
  const given = permissions.filter((p) => role.permissions.includes(p.id));
  const shown = given.filter((p) => !given.some((other) => other.includes.includes(p.id)));
  return shown.map((p) => p.label).join(", ") || "Nothing";
}

function useChanged() {
  const queryClient = useQueryClient();
  return () => {
    // Names and rights show in all of these.
    for (const key of ["roles", "projects", "users", "me"]) queryClient.invalidateQueries({ queryKey: [key] });
  };
}

function RoleCard({ role, permissions, onEdit }: { role: ProjectRoleInfo; permissions: PermissionInfo[]; onEdit?: () => void }) {
  const confirm = useConfirm();
  const changed = useChanged();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: () => api.deleteRole(role.id),
    onSuccess: () => {
      toast(`Deleted ${role.name}`);
      changed();
    },
  });
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border bg-bg px-4 py-3">
      <div className="flex items-start justify-between gap-4">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="break-words text-sm font-medium">{role.name}</span>
          <span className="text-[13px] text-muted">{summary(role, permissions)}</span>
        </div>
        <div className="flex shrink-0 gap-4 text-sm">
          {onEdit && (
            <button type="button" onClick={onEdit} className={textAction}>
              Edit
            </button>
          )}
          <button
            type="button"
            disabled={remove.isPending}
            onClick={async () => {
              if (await confirm({ title: `Delete ${role.name}?`, text: "Only a role that nobody has can be deleted.", action: "Delete" }))
                remove.mutate();
            }}
            className={dangerAction}
          >
            Delete
          </button>
        </div>
      </div>
      {remove.error && (
        <p role="alert" className="text-sm text-danger">
          {remove.error.message}
        </p>
      )}
    </div>
  );
}

function RoleForm({ role, permissions, onDone }: { role?: ProjectRoleInfo; permissions: PermissionInfo[]; onDone: () => void }) {
  const changed = useChanged();
  const toast = useToast();
  const [name, setName] = useState(role?.name ?? "");
  const [chosen, setChosen] = useState<Set<Permission>>(new Set(role?.permissions ?? ["read"]));
  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), permissions: [...chosen] };
      return role ? api.updateRole(role.id, body) : api.createRole(body);
    },
    onSuccess: () => {
      changed();
      toast(role ? "Role saved" : "Role added");
      onDone();
    },
  });
  const toggle = (p: PermissionInfo) => {
    const next = new Set(chosen);
    if (next.has(p.id)) next.delete(p.id);
    else for (const id of [p.id, ...p.includes]) next.add(id);
    setChosen(next);
  };
  /** The chosen permissions this one comes with; it goes when they do. */
  const neededBy = (p: PermissionInfo) => permissions.filter((other) => chosen.has(other.id) && other.includes.includes(p.id));

  return (
    <form
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        save.mutate();
      }}
      className="flex flex-col gap-5 rounded-lg border border-border bg-bg p-4"
    >
      <Field label="Name">
        <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="On call" required minLength={2} maxLength={40} autoFocus />
      </Field>
      {[...new Set(permissions.map((p) => p.group))].map((group) => (
        <fieldset key={group} className="flex flex-col">
          <legend className="mb-1.5 text-sm font-medium text-muted">{group}</legend>
          <div className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
            {permissions
              .filter((p) => p.group === group)
              .map((p) => {
                const needed = neededBy(p);
                return (
                  <label
                    key={p.id}
                    title={needed.length ? `Comes with ${needed.map((n) => n.label).join(", ")}` : undefined}
                    className={`flex items-start gap-2.5 py-1.5 text-sm ${needed.length ? "" : "cursor-pointer"}`}
                  >
                    <input
                      type="checkbox"
                      className="mt-0.5 accent-accent"
                      checked={chosen.has(p.id)}
                      disabled={needed.length > 0}
                      onChange={() => toggle(p)}
                    />
                    <span className="flex min-w-0 flex-col gap-0.5">
                      <span className="font-medium">{p.label}</span>
                      <span className="text-[13px] text-muted">{p.text}</span>
                    </span>
                  </label>
                );
              })}
          </div>
        </fieldset>
      ))}
      <p className="text-[13px] text-subtle">
        Everything that changes a cluster also needs Cluster Changes to be on.
        {role && " People with this role have the new permissions right away; a terminal that is already open stays open."}
      </p>
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      )}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending || name.trim().length < 2 || chosen.size === 0}>
          {save.isPending ? "Saving" : role ? "Save Role" : "Add Role"}
        </button>
        <button type="button" className={secondaryButton} onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}
