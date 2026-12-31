"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";

import { useConfirm } from "@/components/dialog";
import { Choice, control, dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, Switch, textAction } from "@/components/settings/fields";
import { PlanNote } from "@/components/settings/plan-usage";
import { useToast } from "@/components/toast";
import { CodeBlock, Dot } from "@/components/ui";
import { useRoles } from "@/hooks/use-roles";
import { api, type OidcSettings, type Project, type SsoKind, type SsoProvider, type SsoRule, type SsoSettings, type SsoTest } from "@/lib/api";
import { SSO_NAMES } from "@/lib/sso";

const KEY = ["settings", "sso"];
const OIDC_KEY = ["settings", "oidc"];
const KINDS: SsoKind[] = ["oidc", "saml", "ldap"];

type FieldSpec = {
  name: string;
  label: string;
  hint?: string;
  placeholder?: string;
  as?: "secret" | "certificate" | "number";
  options?: [value: string, label: string][];
};
type KindSpec = {
  intro: string;
  /** what to enter at the provider, below KubeiQ's address */
  give: [label: string, path: string][];
  fields: FieldSpec[];
  more: FieldSpec[];
  groupPlaceholder: string;
};

const ADDRESS: FieldSpec = {
  name: "address",
  label: "Address of KubeiQ",
  hint: "As people type it in their browser. Your provider sends them back here",
  placeholder: "https://kubeiq.example.com",
};
const COMMON: FieldSpec[] = [
  { name: "label", label: "Name on the Sign-In Page" },
  {
    name: "recheck_hours",
    label: "Sign in Again After (Hours)",
    hint: "Someone who leaves a group keeps their access until then, at most",
    as: "number",
  },
];
const AUTHORITY: FieldSpec = {
  name: "ca_certificate",
  label: "Certificate Authority",
  hint: "Only when the server's certificate comes from your own authority",
  placeholder: "-----BEGIN CERTIFICATE-----",
  as: "certificate",
};

const SPECS: Record<SsoKind, KindSpec> = {
  oidc: {
    intro: "Create a web application with your provider (Entra ID, Okta, Keycloak and others) and add this redirect URI",
    give: [["Redirect URI", "/api/v1/auth/sso/oidc/callback"]],
    fields: [
      ADDRESS,
      { name: "issuer", label: "Issuer", placeholder: "https://login.example.com/realms/acme" },
      { name: "client_id", label: "Client ID" },
      { name: "client_secret", label: "Client Secret", as: "secret" },
    ],
    more: [
      ...COMMON,
      { name: "scopes", label: "Scopes" },
      { name: "groups_claim", label: "Groups Claim", hint: "The part of the ID token that lists the person's groups" },
      AUTHORITY,
    ],
    groupPlaceholder: "Group name or ID, as in the token",
  },
  saml: {
    intro: "Create a SAML application with your provider and enter these two. Choose signed assertions and a persistent name ID",
    give: [
      ["Entity ID (Audience)", "/api/v1/auth/sso/saml"],
      ["Reply URL (ACS)", "/api/v1/auth/sso/saml/acs"],
    ],
    fields: [
      ADDRESS,
      { name: "entity_id", label: "Provider's Entity ID" },
      { name: "sso_url", label: "Provider's Sign-On URL", placeholder: "https://login.example.com/saml/sso" },
      {
        name: "certificate",
        label: "Signing Certificate",
        hint: "Before your provider changes it, paste the next one below this one",
        placeholder: "-----BEGIN CERTIFICATE-----",
        as: "certificate",
      },
    ],
    more: [
      ...COMMON,
      { name: "groups_attribute", label: "Groups Attribute" },
      { name: "name_attribute", label: "Name Attribute", hint: "What KubeiQ calls the person, usually their email" },
      {
        name: "subject_attribute",
        label: "ID Attribute",
        hint: "Only when your provider has no persistent name ID: an attribute that never changes and never passes to someone else",
      },
    ],
    groupPlaceholder: "Group name or ID, as in the assertion",
  },
  ldap: {
    intro: "People type their directory password on the KubeiQ sign-in page. The connection is always encrypted",
    give: [],
    fields: [
      {
        name: "directory",
        label: "Directory",
        options: [
          ["ad", "Active Directory"],
          ["ldap", "Other LDAP"],
        ],
      },
      {
        name: "security",
        label: "Encryption",
        options: [
          ["ldaps", "LDAPS"],
          ["starttls", "StartTLS"],
        ],
      },
      { name: "host", label: "Server", placeholder: "ldap.example.com" },
      { name: "port", label: "Port", hint: "Usually 636 for LDAPS, 389 for StartTLS", as: "number" },
      {
        name: "bind_dn",
        label: "Service Account",
        hint: "An account that can only read",
        placeholder: "cn=kubeiq,ou=services,dc=example,dc=com",
      },
      { name: "bind_password", label: "Service Account's Password", as: "secret" },
      { name: "base_dn", label: "Search Base", hint: "People and groups are looked for below it", placeholder: "dc=example,dc=com" },
      { name: "login_attribute", label: "Username Attribute", hint: "sAMAccountName or userPrincipalName in Active Directory, often uid elsewhere" },
    ],
    more: [...COMMON, AUTHORITY],
    groupPlaceholder: "cn=kubeiq-admins,ou=groups,dc=example,dc=com",
  },
};

/**
 * Settings › Sign-In: the company's identity provider. One OpenID Connect provider, with people
 * allowed by email, is in every plan (ADR 0039). SAML, LDAP and groups that decide roles need a
 * license (ADR 0031).
 */
export function SsoSection() {
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const licensed = !!plan.data?.features.includes("sso");
  // Only an installation that takes license keys has the paid kinds at all.
  const sso = useQuery({ queryKey: KEY, queryFn: api.ssoSettings, enabled: !!plan.data?.accepts_keys });
  const oidc = useQuery({ queryKey: OIDC_KEY, queryFn: api.oidcSettings, enabled: !!plan.data && !licensed });
  const query = !plan.data ? plan : licensed ? sso : oidc;
  // Turned on while there was a license: SAML, LDAP, or OpenID Connect with groups.
  const ended = KINDS.filter((kind) => sso.data?.providers[kind].enabled && (kind !== "oidc" || oidc.data?.by_groups));

  return (
    <Section
      id="sso"
      title="Company Sign-In"
      preview="with a real Entra ID, Okta, Keycloak or directory"
      description={
        licensed
          ? "People sign in with your identity provider, and their groups there decide what they can do here"
          : "People sign in with your identity provider. You allow them by email under Users"
      }
    >
      <QueryState query={query} rows={4} title="The company sign-in settings did not load" />
      {plan.data &&
        (licensed ? (
          sso.data && <Providers data={sso.data} />
        ) : (
          oidc.data && (
            <div className="flex flex-col gap-6">
              {ended.length > 0 && sso.data && <Ended data={sso.data} on={ended} />}
              {oidc.data.by_groups ? <ByGroups /> : <FreeOidc saved={oidc.data.provider} />}
              <PlanNote flag="sso" className="border-t border-border pt-5 text-sm text-muted">
                SAML, LDAP, and groups at your provider that decide roles are
              </PlanNote>
            </div>
          )
        ))}
    </Section>
  );
}

/** Groups are not set in the free form, and an empty list would remove saved ones. */
const withoutRules = (body: Record<string, unknown>) => Object.fromEntries(Object.entries(body).filter(([name]) => name !== "rules"));

/** The OpenID Connect provider every plan has: the same form without groups. */
function FreeOidc({ saved }: { saved: SsoProvider }) {
  const queryClient = useQueryClient();
  const save = async (body: Record<string, unknown>) => {
    const data = await api.saveOidc(withoutRules(body));
    queryClient.setQueryData(OIDC_KEY, data);
    for (const key of [["auth", "providers"], ["users"], KEY]) queryClient.invalidateQueries({ queryKey: key });
    return data.provider;
  };
  const test = async (body: Record<string, unknown>) => ({ ...(await api.testOidc(withoutRules(body))), member_of: [] });
  return <ProviderForm kind="oidc" saved={saved} save={save} test={test} groups={false} />;
}

/** Groups were set while there was a license. They can be removed, which goes back to allowing people by email. */
function ByGroups() {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const clear = useMutation({
    mutationFn: async () => {
      const now = queryClient.getQueryData<OidcSettings>(OIDC_KEY);
      return api.saveOidc({ ...now?.provider, client_secret: null, rules: [] });
    },
    onSuccess: (data) => {
      queryClient.setQueryData(OIDC_KEY, data);
      for (const key of [["auth", "providers"], ["users"], KEY]) queryClient.invalidateQueries({ queryKey: key });
    },
  });
  return (
    <div className="flex flex-col items-start gap-3 text-sm">
      <p className="text-muted">
        Groups decide who signs in with OpenID Connect. Without them you allow people by email under Users, which is in
        every plan.
      </p>
      <button
        type="button"
        className={secondaryButton}
        disabled={clear.isPending}
        onClick={async () => {
          if (
            await confirm({
              title: "Remove the groups?",
              text: "People who signed in before keep their account and the access they have now. Their groups no longer change it. New people need their email allowed under Users.",
              action: "Remove Groups",
            })
          )
            clear.mutate();
        }}
      >
        Allow People by Email Instead
      </button>
      {clear.error && <p role="alert" className="text-danger">{clear.error.message}</p>}
    </div>
  );
}

function useSaved() {
  const queryClient = useQueryClient();
  return (data: SsoSettings) => {
    queryClient.setQueryData(KEY, data);
    queryClient.invalidateQueries({ queryKey: ["auth", "providers"] });
  };
}

/** The license ended. Whoever has an account keeps signing in; all there is to do is turn it off. */
function Ended({ data, on }: { data: SsoSettings; on: SsoKind[] }) {
  const saved = useSaved();
  const off = useMutation({ mutationFn: (kind: SsoKind) => api.saveSso(kind, { enabled: false }), onSuccess: saved });
  return (
    <div className="flex flex-col gap-4">
      <p role="status" className="rounded-lg border border-warning/40 bg-warning-soft px-3 py-2.5 text-sm">
        The license ended. People who signed in before still can, with the access they have now or less. New people
        cannot, and these settings cannot be changed.{" "}
        <a href="#license" className="font-medium text-accent hover:underline">
          Open License
        </a>
      </p>
      {on.map((kind) => (
        <div key={kind} className="flex items-center justify-between gap-3 text-sm">
          <span>
            {String(data.providers[kind].label)} <span className="text-muted">· {SSO_NAMES[kind]}</span>
          </span>
          <button type="button" className={dangerAction} disabled={off.isPending} onClick={() => off.mutate(kind)}>
            Turn Off
          </button>
        </div>
      ))}
      <p className="text-[13px] text-muted">To give someone a KubeiQ password instead, use Give a Password under Users.</p>
      {off.error && <p role="alert" className="text-sm text-danger">{off.error.message}</p>}
    </div>
  );
}

function Providers({ data }: { data: SsoSettings }) {
  const [kind, setKind] = useState<SsoKind>(KINDS.find((k) => data.providers[k].enabled) ?? "oidc");
  return (
    <div className="flex flex-col gap-6">
      <div role="radiogroup" aria-label="Kind of identity provider" className="flex flex-wrap gap-2">
        {KINDS.map((k) => (
          <Choice key={k} selected={k === kind} onSelect={() => setKind(k)}>
            <span className="flex items-center gap-2">
              {SSO_NAMES[k]}
              {data.providers[k].enabled && <Dot tone="healthy" label="On" />}
            </span>
          </Choice>
        ))}
      </div>
      <LicensedForm key={kind} kind={kind} saved={data.providers[kind]} />
    </div>
  );
}

function LicensedForm({ kind, saved }: { kind: SsoKind; saved: SsoProvider }) {
  const onSaved = useSaved();
  const save = async (body: Record<string, unknown>) => {
    const data = await api.saveSso(kind, body);
    onSaved(data);
    return data.providers[kind];
  };
  return <ProviderForm kind={kind} saved={saved} save={save} test={(body, username) => api.testSso(kind, body, username)} groups />;
}

type FormProps = {
  kind: SsoKind;
  saved: SsoProvider;
  save: (body: Record<string, unknown>) => Promise<SsoProvider>;
  test: (body: Record<string, unknown>, username: string) => Promise<SsoTest>;
  /** Whether groups at the provider can be given roles here. */
  groups: boolean;
};

function ProviderForm({ kind, saved, save: send, test: tryOut, groups }: FormProps) {
  const spec = SPECS[kind];
  const more = groups ? spec.more : spec.more.filter((f) => f.name !== "groups_claim");
  const all = [...spec.fields, ...more];
  const toast = useToast();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const [enabled, setEnabled] = useState(saved.enabled);
  const [rules, setRules] = useState<SsoRule[]>(saved.rules);
  const [values, setValues] = useState<Record<string, string>>(
    Object.fromEntries(all.map((f) => [f.name, f.as === "secret" ? "" : String(saved[f.name] ?? "")])),
  );
  const [username, setUsername] = useState("");
  // Which addresses open an invitation (OpenID Connect, people allowed by email).
  const [unstated, setUnstated] = useState(saved.email_unstated === true);
  const [fromName, setFromName] = useState(saved.email_from_username === true);

  const body = () => ({
    enabled,
    rules: rules.filter((r) => r.group.trim()),
    ...(kind === "oidc" ? { email_unstated: unstated, email_from_username: fromName } : {}),
    ...Object.fromEntries(
      all.map((f) => {
        const value = values[f.name];
        if (f.as === "number") return [f.name, Number(value)];
        if (f.as === "secret") return [f.name, value || null]; // null keeps the saved one
        return [f.name, value.trim()];
      }),
    ),
  });
  const save = useMutation({
    mutationFn: () => send(body()),
    onSuccess: (provider) => {
      setRules(provider.rules);
      setValues((v) => ({ ...v, ...Object.fromEntries(all.filter((f) => f.as === "secret").map((f) => [f.name, ""])) }));
      toast("Company sign-in saved");
    },
  });
  const test = useMutation({ mutationFn: () => tryOut(body(), username.trim()) });
  const field = (f: FieldSpec) => (
    <SpecField
      key={f.name}
      spec={f}
      value={values[f.name]}
      secretSet={!!saved.secret_set}
      onChange={(value) => {
        setValues((v) => ({ ...v, [f.name]: value }));
        // The usual port goes with the encryption, unless someone chose another one.
        if (f.name === "security") setValues((v) => (["636", "389"].includes(v.port) ? { ...v, port: value === "ldaps" ? "636" : "389" } : v));
      }}
    />
  );
  const found = test.data?.member_of.filter((g) => !rules.some((r) => r.group.toLowerCase() === g.toLowerCase())) ?? [];

  return (
    <form
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        save.mutate();
      }}
      className="flex flex-col gap-6"
    >
      <Switch checked={enabled} onChange={setEnabled} label={`Sign in with ${SSO_NAMES[kind]}`} />
      <div className="flex flex-col gap-3">
        <p className="text-[13px] text-muted">{spec.intro}</p>
        {spec.give.map(([label, path]) => (
          <div key={label} className="flex flex-col gap-2">
            <span className="text-sm font-medium">{label}</span>
            <CodeBlock text={`${values.address.trim().replace(/\/+$/, "")}${path}`} className="whitespace-pre-wrap break-all" />
          </div>
        ))}
      </div>
      <div className={`grid items-start gap-5 ${kind === "ldap" ? "sm:grid-cols-2" : ""}`}>{spec.fields.map(field)}</div>

      {groups && (
        <Rules rules={rules} onChange={setRules} projects={projects.data ?? []} placeholder={spec.groupPlaceholder} optional={kind === "oidc"} />
      )}

      <details className="group">
        <summary className="cursor-pointer text-sm font-medium text-muted hover:text-fg">More Options</summary>
        <div className="mt-4 grid items-start gap-5 sm:grid-cols-2">{more.map(field)}</div>
        {kind === "oidc" && (
          <div className="mt-6 flex flex-col gap-4">
            <div className="flex flex-col gap-1">
              <span className="text-sm font-medium">Whose Invitation Is Whose</span>
              <p className="text-[13px] text-muted">
                Someone you allowed by email gets the account at their first sign-in, when your provider says it verified that
                email for them. Turn these on only if your provider needs it, and only if people cannot change the value for
                themselves there: whoever can set it to an allowed email takes that invitation.
              </p>
            </div>
            <div className="flex flex-col gap-1.5">
              <Switch checked={fromName} onChange={setFromName} label="Use the sign-in name as the email" />
              <p className="text-[13px] text-muted">
                For Microsoft Entra ID, which sends the sign-in name and no verified email. Safe when only your directory
                admins can change sign-in names, and the application takes accounts of your organization only.
              </p>
            </div>
            <div className="flex flex-col gap-1.5">
              <Switch checked={unstated} onChange={setUnstated} label="Accept an email the provider does not call verified" />
              <p className="text-[13px] text-muted">
                For providers that send an email without saying whether it was verified. An email the provider calls
                unverified is never used.
              </p>
            </div>
            {(fromName || unstated) && (
              <p role="status" className="rounded-lg border border-warning/40 bg-warning-soft px-3 py-2.5 text-sm">
                Check at your provider that people cannot edit this value themselves. An invitation to be an admin still waits
                for an admin to confirm it under Users.
              </p>
            )}
          </div>
        )}
      </details>

      <div className="flex flex-col gap-3 border-t border-border pt-5">
        {kind === "ldap" && (
          <Field label="Look Up Someone" hint="Optional. Test Connection then shows their groups and what they would get. No password needed">
            <input
              className={input}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="Their username"
              autoCapitalize="none"
              spellCheck={false}
            />
          </Field>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" className={primaryButton} disabled={save.isPending}>
            {save.isPending ? "Saving" : "Save"}
          </button>
          <button type="button" className={secondaryButton} disabled={test.isPending} onClick={() => test.mutate()}>
            {test.isPending ? "Testing" : "Test Connection"}
          </button>
        </div>
        {save.error && <p role="alert" className="text-sm text-danger">{save.error.message}</p>}
        {test.error && <p role="alert" className="text-sm text-danger">{test.error.message}</p>}
        {test.data && !test.isPending && (
          <p role="status" className="flex items-start gap-2 text-sm">
            <span className="pt-1.5">
              <Dot tone={test.data.ok ? "healthy" : "critical"} label={test.data.ok ? "Works" : "Does not work"} />
            </span>
            <span className="min-w-0 break-words">{test.data.message}</span>
          </p>
        )}
        {found.length > 0 && (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {found.map((group) => (
              <li key={group} className="flex items-center justify-between gap-3 px-3 py-2">
                <code className="min-w-0 break-all font-mono text-xs">{group}</code>
                <button
                  type="button"
                  className={`${textAction} shrink-0`}
                  onClick={() => setRules([...rules, { group, role: "viewer", project_id: projects.data?.[0]?.id ?? null }])}
                >
                  Add Group
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </form>
  );
}

function SpecField({ spec, value, secretSet, onChange }: { spec: FieldSpec; value: string; secretSet: boolean; onChange: (value: string) => void }) {
  let box: ReactNode;
  if (spec.options)
    box = (
      <select className={input} value={value} onChange={(e) => onChange(e.target.value)}>
        {spec.options.map(([id, label]) => (
          <option key={id} value={id}>
            {label}
          </option>
        ))}
      </select>
    );
  else if (spec.as === "certificate")
    box = (
      <textarea
        className={`${input} h-28 resize-y py-2 font-mono !text-xs`}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={spec.placeholder}
        spellCheck={false}
      />
    );
  else
    box = (
      <input
        className={input}
        type={spec.as === "secret" ? "password" : spec.as === "number" ? "number" : "text"}
        min={spec.as === "number" ? 1 : undefined}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={spec.as === "secret" && secretSet ? "••••••••" : spec.placeholder}
        autoComplete={spec.as === "secret" ? "new-password" : "off"}
        spellCheck={false}
      />
    );
  const hint = spec.as !== "secret" ? spec.hint : secretSet ? "Saved. Type a new one to replace it" : "Encrypted when saved, and never shown again";
  return (
    <Field label={spec.label} hint={hint}>
      {box}
    </Field>
  );
}

/** Which group gets which role. Admin counts everywhere, the others in one project. */
function Rules({
  rules,
  onChange,
  projects,
  placeholder,
  optional,
}: {
  rules: SsoRule[];
  onChange: (rules: SsoRule[]) => void;
  projects: Project[];
  placeholder: string;
  /** OpenID Connect also works with no groups: people are then allowed by email. */
  optional: boolean;
}) {
  const set = (index: number, patch: Partial<SsoRule>) => onChange(rules.map((r, i) => (i === index ? { ...r, ...patch } : r)));
  const first = projects[0]?.id ?? null;
  const roles = useRoles();
  return (
    <fieldset className="flex flex-col gap-3">
      <legend className="mb-1 text-sm font-medium">Groups</legend>
      <p className="text-[13px] text-muted">
        Only people in one of these groups can sign in. Someone in several gets all of it. What you set by hand under
        Users and Projects is kept
        {optional && ". With no groups here, you allow people by email under Users instead"}
      </p>
      {rules.map((rule, index) => (
        <div
          key={index}
          className="grid grid-cols-2 items-center gap-2 rounded-lg border border-border bg-bg p-2 sm:grid-cols-[minmax(0,1fr)_minmax(104px,140px)_minmax(0,160px)_auto]"
        >
          <input
            className={`${control} col-span-2 w-full font-mono !text-xs sm:col-span-1`}
            value={rule.group}
            onChange={(e) => set(index, { group: e.target.value })}
            placeholder={placeholder}
            aria-label="Group"
            spellCheck={false}
          />
          <select
            className={`${control} w-full`}
            value={rule.role}
            aria-label="Role"
            onChange={(e) => {
              const role = e.target.value as SsoRule["role"];
              set(index, { role, project_id: role === "admin" ? null : (rule.project_id ?? first) });
            }}
          >
            {roles.options(rule.role).map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
            <option value="admin">Admin</option>
          </select>
          {rule.role === "admin" ? (
            <span className="px-2.5 text-sm text-muted">Everywhere</span>
          ) : (
            <select className={`${control} w-full`} value={rule.project_id ?? ""} aria-label="Project" onChange={(e) => set(index, { project_id: e.target.value || null })}>
              {!projects.some((p) => p.id === rule.project_id) && <option value="">Choose a project</option>}
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}
          <button type="button" className={`px-2 text-left ${dangerAction}`} onClick={() => onChange(rules.filter((_, i) => i !== index))}>
            Remove
          </button>
        </div>
      ))}
      <div>
        <button
          type="button"
          className="text-sm text-accent hover:underline"
          onClick={() => onChange([...rules, { group: "", role: first ? "viewer" : "admin", project_id: first }])}
        >
          Add Group
        </button>
      </div>
    </fieldset>
  );
}
