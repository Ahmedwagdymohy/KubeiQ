"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { PlanUsage, Waitlist } from "@/components/settings/plan-usage";
import { dangerAction, Field, input, primaryButton, QueryState, Section, textAction } from "@/components/settings/fields";
import { SecretOnce } from "@/components/settings/secret-once";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { useRoles } from "@/hooks/use-roles";
import { api, atLimit, type InviteRole, type Role, type User } from "@/lib/api";
import { isCompanyAccount, SSO_NAMES } from "@/lib/sso";

export function UsersSection() {
  const queryClient = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const methods = useQuery({ queryKey: ["auth", "providers"], queryFn: api.signInMethods });
  const company = !!methods.data?.sso.length;
  const [secret, setSecret] = useState<{ username: string; password: string } | null>(null);
  const toast = useToast();

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["users"] });
    queryClient.invalidateQueries({ queryKey: ["projects"] });
  };
  const showPassword = (user: User) => {
    if (user.password) setSecret({ username: user.username, password: user.password });
    refresh();
  };

  const data = users.data;
  const full = !!data && atLimit({ used: data.users.length, max: data.max_users });

  return (
    <Section
      id="users"
      title="Users"
      description={company ? "People allowed to sign in. Those in your company groups join at their first sign-in; allow anyone else by email" : "People allowed to sign in. Allow someone by email and give them a role; nobody else can sign in"}
      aside={
        data && (
          <PlanUsage used={data.users.length} max={data.max_users} plan={data.plan} noun={["user", "users"]} />
        )
      }
    >
      <div className="flex flex-col gap-4">
        {secret && (
          <SecretOnce label={`Password for ${secret.username}`} value={secret.password} />
        )}
        <QueryState query={users} rows={4} title="The users did not load" />
        {data && (
          <div className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {data.users.map((user) => (
              <UserRow key={user.id} user={user} onChanged={showPassword} />
            ))}
          </div>
        )}
        {full ? (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-muted">
              The {data.plan} plan includes up to {data.max_users} users.
            </p>
            {plan.data && <Waitlist url={plan.data.waitlist_url} emphasis />}
          </div>
        ) : (
          data && (
            <AllowUser
              company={company}
              onAdded={(user) => {
                if (!user.password) toast(`${user.username} can now sign in with Google`);
                showPassword(user);
              }}
            />
          )
        )}
      </div>
    </Section>
  );
}

function UserRow({ user, onChanged }: { user: User; onChanged: (user: User) => void }) {
  const me = useMe();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const update = useMutation({
    mutationFn: (body: { role?: Role; reset_password?: boolean }) => api.updateUser(user.id, body),
    onSuccess: onChanged,
  });
  const remove = useMutation({
    mutationFn: () => api.deleteUser(user.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["users"] });
      toast(user.status === "invited" ? `Invitation for ${user.username} revoked` : `Removed ${user.username}`);
    },
  });
  const resetTwoFactor = useMutation({
    mutationFn: () => api.resetTwoFactor(user.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["users"] });
      toast(`Two-factor sign-in reset for ${user.username}`);
    },
  });
  const invited = user.status === "invited";
  const isMe = me.data?.username === user.username;
  const company = isCompanyAccount(user.auth_provider);
  const access = user.builtin
    ? me.data?.hosted
      ? "KubeiQ Cloud support. Every sign-in is in the activity log"
      : "Signs in with the master key"
    : user.role === "admin"
      ? user.group_admin
        ? "Full access through a company group"
        : "Full access"
      : user.projects.length
        ? user.projects.map((p) => `${p.project} (${p.role_name})`).join(", ")
        : "No projects yet";

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="text-sm font-medium">
          {user.username}
          <span className="ml-2 text-xs font-normal text-muted">
            {user.role === "admin" ? "Admin" : "User"}
            {user.auth_provider === "google" && " · Google"}
            {isCompanyAccount(user.auth_provider) && ` · ${SSO_NAMES[user.auth_provider]}`}
            {user.two_factor && " · Two-factor on"}
          </span>
          {invited && (
            <span className="ml-2 rounded-full bg-warning/10 px-2 py-0.5 text-[11px] font-medium text-warning">Invited</span>
          )}
        </span>
        <span className="text-xs text-subtle">
          {access}
          {user.last_sign_in ? (
            <>
              {" · Last signed in "}
              <TimeAgo value={user.last_sign_in} />
            </>
          ) : invited ? (
            " · Has not signed in yet"
          ) : (
            ""
          )}
        </span>
      </div>
      {!user.builtin && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
          {!user.group_admin && (
            <button
              type="button"
              className={textAction}
              disabled={update.isPending}
              onClick={() => update.mutate({ role: user.role === "admin" ? "user" : "admin" })}
            >
              {user.role === "admin" ? "Make User" : "Make Admin"}
            </button>
          )}
          {invited && user.auth_provider === "google" ? (
            <button
              type="button"
              className={textAction}
              onClick={() =>
                navigator.clipboard
                  ?.writeText(`${window.location.origin}/login`)
                  .then(() => toast("Sign-in link copied"))
                  .catch(() => toast.error("Could not copy. Your browser blocked the clipboard"))
              }
              title="They sign in with Google at this address"
            >
              Copy Sign-In Link
            </button>
          ) : (
            <button
              type="button"
              className={textAction}
              disabled={update.isPending}
              onClick={async () => {
                if (
                  await confirm(company ? {
                    title: `Give ${user.username} a KubeiQ password?`,
                    text: "They sign in with it instead of the company account and keep the access they have now. Their company groups no longer change it, also when they leave. The password is shown once, for you to share.",
                    action: "Create Password",
                  } : {
                    title: invited ? `Create a new password for ${user.username}?` : `Reset the password for ${user.username}?`,
                    text: invited ? "The old one stops working. The new one is shown once, for you to share." : `They are signed out and their API tokens stop working. The new password is shown once, for you to share.${user.two_factor ? " Two-factor sign-in stays on." : ""}`,
                    action: invited ? "Create Password" : "Reset Password",
                  })
                )
                  update.mutate({ reset_password: true });
              }}
            >
              {invited ? "New Password" : company ? "Give a Password" : "Reset Password"}
            </button>
          )}
          {user.two_factor && !isMe && (
            <button
              type="button"
              className={textAction}
              disabled={resetTwoFactor.isPending}
              onClick={async () => {
                if (
                  await confirm({
                    title: `Reset two-factor sign-in for ${user.username}?`,
                    text: "For a lost device. They are signed out, and their password alone signs them in until they set it up again. If the device was stolen, reset the password too.",
                    action: "Reset Two-Factor",
                  })
                )
                  resetTwoFactor.mutate();
              }}
            >
              Reset Two-Factor
            </button>
          )}
          {!isMe && (
            <button
              type="button"
              className={dangerAction}
              disabled={remove.isPending}
              onClick={async () => {
                if (
                  await confirm(
                    invited
                      ? { title: `Revoke the invitation for ${user.username}?`, text: "They can no longer sign in.", action: "Revoke" }
                      : { title: `Remove ${user.username}?`, text: "They lose access right away and are signed out.", action: "Remove" },
                  )
                )
                  remove.mutate();
              }}
            >
              {invited ? "Revoke Invitation" : "Remove"}
            </button>
          )}
        </div>
      )}
      {(update.error || remove.error || resetTwoFactor.error) && (
        <p role="alert" className="w-full text-xs text-danger">
          {(update.error ?? remove.error ?? resetTwoFactor.error)?.message}
        </p>
      )}
    </div>
  );
}

/** What each built-in role gives, below the picker. A custom one says so in Projects. */
const ROLE_TEXT: Record<string, (project: string) => string> = {
  viewer: (p) => `Sees the clusters of ${p} and investigates`,
  editor: (p) => `Like a viewer, and makes changes in ${p} when cluster changes are on`,
  admin: () => "Full access, including Settings and users",
};

/** Allow someone to sign in: their email and a role. Nobody else can sign in (ADR 0013). */
function AllowUser({ company, onAdded }: { company: boolean; onAdded: (user: User) => void }) {
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const methods = useQuery({ queryKey: ["auth", "providers"], queryFn: api.signInMethods });
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<InviteRole>("viewer");
  const [projectId, setProjectId] = useState("");
  const roles = useRoles();
  const list = projects.data ?? [];
  const project = list.find((p) => p.id === projectId) ?? list[0];
  const google = Boolean(methods.data?.google);

  const allow = useMutation({
    mutationFn: () =>
      api.inviteUser({
        email: email.trim().toLowerCase(),
        role,
        ...(role !== "admin" && project ? { project_id: project.id } : {}),
      }),
    onSuccess: (user) => {
      setEmail("");
      onAdded(user);
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    allow.mutate();
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-4 rounded-lg border border-border bg-bg p-4">
      <span className="text-sm font-medium">Allow Someone</span>
      <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_160px_auto] sm:items-end">
        <Field label="Email">
          <input
            className={input}
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="name@company.com"
            autoCapitalize="none"
            spellCheck={false}
            required
          />
        </Field>
        <Field label="Role">
          <select className={input} value={role} onChange={(e) => setRole(e.target.value as InviteRole)}>
            {roles.options().map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
            <option value="admin">Admin</option>
          </select>
        </Field>
        <button type="submit" className={`${primaryButton} h-10`} disabled={allow.isPending || !email.trim()}>
          {allow.isPending ? "Allowing" : "Allow"}
        </button>
      </div>
      {role !== "admin" && list.length > 1 && (
        <Field label="Project">
          <select className={input} value={project?.id ?? ""} onChange={(e) => setProjectId(e.target.value)}>
            {list.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>
      )}
      <p className="text-[13px] text-muted">{(ROLE_TEXT[role] ?? ((p: string) => `Your own role ${roles.nameOf(role)}, in ${p}`))(project?.name ?? "the project")}</p>
      {allow.error && <p className="text-sm text-danger">{allow.error.message}</p>}
      <p className="text-[13px] text-subtle">
        {company && "People in your company groups do not need this. "}
        {google
          ? `They sign in with Google using this email.${company ? "" : " Nobody else can sign in."}`
          : "Sign in with Google is off, so KubeiQ creates a password to share with them once. Turn on Google under Sign-In to skip passwords."}
      </p>
    </form>
  );
}
