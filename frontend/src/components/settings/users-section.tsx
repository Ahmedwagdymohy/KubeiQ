"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { MoreRoom, PlanUsage } from "@/components/settings/plan-usage";
import { dangerAction, Field, input, primaryButton, QueryState, Section, textAction } from "@/components/settings/fields";
import { SecretOnce } from "@/components/settings/secret-once";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { useRoles } from "@/hooks/use-roles";
import { api, atLimit, type InviteRole, type InviteWay, type Role, type User } from "@/lib/api";
import { isCompanyAccount, SSO_NAMES } from "@/lib/sso";

export function UsersSection() {
  const queryClient = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const methods = useQuery({ queryKey: ["auth", "providers"], queryFn: api.signInMethods });
  const ways = users.data?.invite_with ?? [];
  const oidc = methods.data?.sso.find((option) => option.id === "oidc");
  // People in the provider's groups join by themselves: SAML, LDAP, or OpenID Connect with groups.
  const company = !!methods.data?.sso.some((option) => option.id !== "oidc" || !ways.includes("oidc"));
  const wayName = (way: InviteWay) => (way === "google" ? "Google" : (oidc?.label ?? "your company account"));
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
              <UserRow key={user.id} user={user} onChanged={showPassword} companyName={ways.includes("oidc") ? wayName("oidc") : null} />
            ))}
          </div>
        )}
        {full ? (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-muted">
              The {data.plan} plan includes up to {data.max_users} users.
            </p>
            {plan.data && <MoreRoom url={plan.data.pricing_url} />}
          </div>
        ) : (
          data && (
            <AllowUser
              company={company}
              ways={ways}
              wayName={wayName}
              onAdded={(user) => {
                if (!user.password) toast(`${user.username} can now sign in with ${wayName(user.auth_provider === "oidc" ? "oidc" : "google")}`);
                showPassword(user);
              }}
            />
          )
        )}
      </div>
    </Section>
  );
}

/** `companyName`: the OpenID Connect provider's name where admins allow people by email, so an account can be moved to it. */
const MATCHED: Record<string, string> = {
  verified: "Your provider verified the email",
  unstated: "Your provider did not say the email is verified. Accepted because of a switch under Sign-In",
  username: "Taken from their sign-in name. Accepted because of a switch under Sign-In",
};

/** What cannot be chosen by the person: the provider's own ID for them, and how their email came to count. */
function IdentityFacts({ identity }: { identity: NonNullable<User["identity"]> }) {
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[13px]">
      <dt className="text-muted">ID at the provider</dt>
      <dd className="min-w-0 break-all font-mono text-xs leading-5">{identity.subject}</dd>
      <dt className="text-muted">Email</dt>
      <dd>{identity.matched_by ? MATCHED[identity.matched_by] : "Not used: this account did not come from an invitation"}</dd>
      <dt className="text-muted">First sign-in</dt>
      <dd>
        <TimeAgo value={identity.since} />
      </dd>
    </dl>
  );
}

function UserRow({ user, onChanged, companyName }: { user: User; onChanged: (user: User) => void; companyName: string | null }) {
  const me = useMe();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const update = useMutation({
    mutationFn: (body: { role?: Role; reset_password?: boolean; company_sign_in?: boolean }) => api.updateUser(user.id, body),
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
  const firstSignIn = useMutation({
    mutationFn: (theirs: boolean) => (theirs ? api.confirmFirstSignIn(user.id) : api.refuseFirstSignIn(user.id)),
    onSuccess: (_, theirs) => {
      queryClient.invalidateQueries({ queryKey: ["users"] });
      toast(theirs ? `${user.username} can sign in now` : `The invitation for ${user.username} is open again`);
    },
  });
  const invited = user.status === "invited";
  const waiting = user.status === "waiting";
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
          {waiting && (
            <span className="ml-2 rounded-full bg-warning/10 px-2 py-0.5 text-[11px] font-medium text-warning">Confirm</span>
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
          ) : waiting ? (
            " · Cannot sign in until you confirm"
          ) : (
            ""
          )}
        </span>
      </div>
      {waiting && (
        <div role="status" className="order-last flex w-full flex-col gap-2 rounded-lg border border-warning/40 bg-warning-soft px-3 py-2.5 text-sm">
          <p>
            Someone signed in at your provider and took this admin invitation
            {user.identity && (
              <>
                {" "}
                <TimeAgo value={user.identity.since} />
              </>
            )}
            . The provider calls them <span className="font-medium break-words">{user.waiting_as}</span>. Ask {user.username} whether
            that was them before you confirm: a name can be chosen, and whoever you confirm becomes an admin.
          </p>
          {user.identity && <IdentityFacts identity={user.identity} />}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <button type="button" className={textAction} disabled={firstSignIn.isPending} onClick={() => firstSignIn.mutate(true)}>
              It Was Them
            </button>
            <button type="button" className={dangerAction} disabled={firstSignIn.isPending} onClick={() => firstSignIn.mutate(false)}>
              Not Them
            </button>
          </div>
          {firstSignIn.error && <p role="alert" className="text-danger">{firstSignIn.error.message}</p>}
        </div>
      )}
      {!user.builtin && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
          {!user.group_admin && (
            <button
              type="button"
              className={textAction}
              disabled={update.isPending}
              onClick={async () => {
                if (user.role === "admin") return update.mutate({ role: "user" });
                // Whoever signs in to this account at the provider becomes the admin: show who that is.
                const sure =
                  !user.identity ||
                  (await confirm({
                    title: `Make ${user.username} an admin?`,
                    text: (
                      <span className="flex flex-col gap-3">
                        <span>
                          The person who signs in to this account at your provider gets full access.
                          {user.identity.matched_by && " Nobody confirmed who took this invitation, so check that it is them."}
                        </span>
                        <IdentityFacts identity={user.identity} />
                      </span>
                    ),
                    action: "Make Admin",
                  }));
                if (sure) update.mutate({ role: "admin" });
              }}
            >
              {user.role === "admin" ? "Make User" : "Make Admin"}
            </button>
          )}
          {companyName && !company && user.username.includes("@") && (
            <button
              type="button"
              className={textAction}
              disabled={update.isPending}
              onClick={async () => {
                if (
                  await confirm({
                    title: `Have ${user.username} sign in with ${companyName}?`,
                    text: "Their password stops working and they are signed out. They keep their roles. The account goes to whoever your provider names with this email at the next sign-in.",
                    action: "Use Company Sign-In",
                  })
                )
                  update.mutate({ company_sign_in: true });
              }}
            >
              Use Company Sign-In
            </button>
          )}
          {invited && (user.auth_provider === "google" || user.auth_provider === "oidc") ? (
            <button
              type="button"
              className={textAction}
              onClick={() =>
                navigator.clipboard
                  ?.writeText(`${window.location.origin}/login`)
                  .then(() => toast("Sign-in link copied"))
                  .catch(() => toast.error("Could not copy. Your browser blocked the clipboard"))
              }
              title="They sign in at this address"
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
function AllowUser({
  company,
  ways,
  wayName,
  onAdded,
}: {
  company: boolean;
  ways: InviteWay[];
  wayName: (way: InviteWay) => string;
  onAdded: (user: User) => void;
}) {
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const [chosen, setChosen] = useState<InviteWay | null>(null);
  const way = chosen && ways.includes(chosen) ? chosen : (ways[0] ?? null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<InviteRole>("viewer");
  const [projectId, setProjectId] = useState("");
  const roles = useRoles();
  const list = projects.data ?? [];
  const project = list.find((p) => p.id === projectId) ?? list[0];

  const allow = useMutation({
    mutationFn: () =>
      api.inviteUser({
        email: email.trim().toLowerCase(),
        role,
        ...(role !== "admin" && project ? { project_id: project.id } : {}),
        ...(way ? { sign_in: way } : {}),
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
      {ways.length > 1 && (
        <Field label="Signs In With">
          <select className={input} value={way ?? ""} onChange={(e) => setChosen(e.target.value as InviteWay)}>
            {ways.map((w) => (
              <option key={w} value={w}>
                {wayName(w)}
              </option>
            ))}
          </select>
        </Field>
      )}
      <p className="text-[13px] text-muted">{(ROLE_TEXT[role] ?? ((p: string) => `Your own role ${roles.nameOf(role)}, in ${p}`))(project?.name ?? "the project")}</p>
      {allow.error && <p className="text-sm text-danger">{allow.error.message}</p>}
      <p className="text-[13px] text-subtle">
        {company && "People in your company groups do not need this. "}
        {way
          ? `They sign in with ${wayName(way)} using this email.${company ? "" : " Nobody else can sign in."}`
          : "KubeiQ creates a password to share with them once. Turn on Google or your company's sign-in under Sign-In to skip passwords."}
      </p>
    </form>
  );
}
