import type { ReactNode } from "react";

import { FeatureRows, Screen } from "@/components/blocks";
import { CommandBlock } from "@/components/command-block";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { DataTable } from "@/components/table";
import { Action, rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { CONNECT_SCRIPT_URL, GITHUB_URL, guide, READONLY_ROLE_URL, SECURITY_POLICY_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Security",
  description:
    "What KubeiQ can read in your cluster, what it masks before an AI model sees anything, what it records, and how to report a vulnerability.",
  path: "/security",
});

const inline = "font-semibold underline decoration-2 underline-offset-4";
const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";
const REDACTION_URL = `${GITHUB_URL}/blob/main/backend/src/kubeiq/security/redaction.py`;

/** deploy/rbac/kubeiq-readonly.yaml, grouped for reading. Every rule is get, list and watch. */
const ROLE: { area: string; resources: string }[] = [
  {
    area: "Workloads",
    resources: "Pods and their logs, Deployments, ReplicaSets, StatefulSets, DaemonSets and their earlier versions, ReplicationControllers, Jobs, CronJobs, HorizontalPodAutoscalers, PodDisruptionBudgets",
  },
  {
    area: "Network",
    resources: "Services, Endpoints, EndpointSlices, Ingresses, IngressClasses, NetworkPolicies, Gateways, HTTPRoutes, GRPCRoutes, GatewayClasses, the policies of Calico, Cilium and Istio, admin network policies",
  },
  {
    area: "Config and Storage",
    resources: "ConfigMaps, PersistentVolumeClaims, PersistentVolumes, StorageClasses, CSIDrivers, ResourceQuotas, LimitRanges",
  },
  {
    area: "Cluster",
    resources: "Nodes, Namespaces, Events, PriorityClasses, CustomResourceDefinitions, node and pod usage from metrics-server",
  },
  {
    area: "Access and Admission",
    resources: "ServiceAccounts, Roles, RoleBindings, ClusterRoles, ClusterRoleBindings, admission webhooks and policies, Kyverno and Gatekeeper policies and their reports",
  },
  {
    area: "Add-ons, if You Run Them",
    resources: "Argo CD and Flux apps, Argo Rollouts, cert-manager certificates and issuers, KEDA, Karpenter, reports of Trivy Operator and Kubescape, kagent agents, KServe models",
  },
  {
    area: "Secrets",
    resources: "Not in the role. With this access KubeiQ cannot read or list Secrets",
  },
];

const REDACTED = [
  {
    title: "Values Behind Sensitive Names",
    text: "Anything set under a name that holds password, secret, token, key, credential, auth, cookie, DSN or connection string, in logs, environment variables and config. The name stays, the value is masked",
  },
  {
    title: "Tokens That Say What They Are",
    text: "Keys in the formats of AWS, GitHub, GitLab, Slack, Stripe, Google, SendGrid, npm, Hugging Face, DigitalOcean and Shopify, and the sk- keys of OpenAI and Anthropic",
  },
  {
    title: "Credentials in Transit",
    text: "Passwords inside URLs, Bearer and Basic authorization headers, JSON Web Tokens and PEM private keys",
  },
  {
    title: "Long Random Strings",
    text: "A long, random-looking string with no name to go by is masked too. Image digests, container IDs and object UIDs are left alone, because a diagnosis needs them",
  },
  {
    title: "What Is Kept on Purpose",
    text: "The names of Secrets and ConfigMaps, and fields such as secretName and secretKeyRef. A missing Secret is found by its name, never by its value",
  },
];

const MODEL = [
  {
    title: "With No Model",
    text: "Nothing leaves your network. Known failures still get a root cause and a fix command from rules that run inside KubeiQ",
  },
  {
    title: "With a Model",
    text: "KubeiQ sends the model you chose a bounded excerpt of what the question needs: log lines, events, the status of pods and workloads, ConfigMap contents. All of it is masked first, and every message is masked once more at the last step before it is sent",
  },
  {
    title: "With a Local Model",
    text: "Point KubeiQ at Ollama or another model on your own network and the excerpt stays there too",
  },
  {
    title: "Cluster Text Is Data",
    text: "Anyone who can write a log line can write to a model that reads it. Text from the cluster is marked as data first, and the commands in a model's answer are checked against a strict grammar. One that does not pass, or that would print a Secret, is taken out",
  },
  {
    title: "Inside Your Namespaces",
    text: "The assistant, the incident chat and AI investigations only look at the namespaces the signed-in user may read",
  },
  {
    title: "A Daily Budget",
    text: "Settings, AI Model shows the tokens used per day and takes a daily cap. Scheduled scans do not use the model unless you switch that on",
  },
];

const HARDENING: { title: string; text: ReactNode }[] = [
  {
    title: "Private Clusters Open No Port",
    text: "The KubeiQ Agent connects out from the cluster and uses its own read-only account there. KubeiQ stores no credentials for that cluster, and you can cut the agent off at any time",
  },
  {
    title: "Kubeconfigs Cannot Run Programs",
    text: "An uploaded kubeconfig that logs in through a plugin or points at files on disk is refused, at upload and again at connect",
  },
  {
    title: "Saved Keys Are Encrypted",
    text: "AI keys and kubeconfigs saved in Settings are encrypted at rest and write-only: the app shows that a key is set, never the key",
  },
  {
    title: "Webhooks Stay Outside",
    text: "Alert webhooks cannot reach loopback or cloud metadata addresses, or private networks unless you allow it, and do not follow redirects",
  },
  {
    title: "Two-Factor Sign-In",
    text: "Codes from an authenticator app, with backup codes. An admin can require it for everyone who signs in with a password",
  },
  {
    title: "AI Tools Can Only Propose",
    text: "API tokens and the MCP server see what their owner may see, with secrets masked. A tool may propose a change; only a signed-in person can approve it in KubeiQ, and only where cluster changes are on",
  },
  {
    title: "Scanners Are Pinned",
    text: "Trivy and Kubescape are fixed to exact checksums in KubeiQ's code. They reach the cluster through a proxy that refuses every write and every Secret",
  },
  {
    title: "Access Per Project",
    text: "Users belong to projects as viewers or editors, and a project holds its clusters and namespaces. Sign in with Google is invite only",
  },
];

export default function SecurityPage() {
  return (
    <>
      <FieldHero
        lines={["Read", "Only"]}
        shape="screen"
        sentence="KubeiQ runs on your servers, reads your clusters with a role you can inspect, and changes nothing until an admin allows it"
        figure={
          <Screen
            dark="/screens/activity.webp"
            alt="Settings, Activity: sign-ins and every cluster change with who and when"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      />

      <section data-reveal className="frame flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            The Read-Only Role
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[48ch] flex-col gap-4 text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            <p>
              The connect command creates a namespace called kubeiq, a service account in it and one
              ClusterRole. The role can get, list and watch the kinds below, and nothing else. KubeiQ never
              gets your own credentials
            </p>
            <a href={READONLY_ROLE_URL} className={inline}>
              Read the role file
            </a>
          </div>
        </div>
        <div data-rise style={rise(2)}>
          <DataTable
            caption="What the read-only role can read"
            head={["Area", "What KubeiQ Can Read"]}
            rows={ROLE.map((r) => ({ key: r.area, cells: [r.area, r.resources] }))}
            minWidth={560}
          />
        </div>
        <div data-rise className="grid gap-6 md:grid-cols-12">
          <p className="max-w-[48ch] text-lg leading-relaxed md:col-span-5">
            Take the access away at any time. This removes the role, its bindings and the namespace from
            the cluster:
          </p>
          <div className="min-w-0 md:col-span-6 md:col-start-7">
            <CommandBlock commands={[`curl -fsSL ${CONNECT_SCRIPT_URL} | sh -s -- --remove`]} />
          </div>
        </div>
      </section>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-inverse text-inverse-ink">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className="text-[13vw] font-extrabold leading-[0.9] tracking-[-0.045em] md:col-span-6 md:text-[clamp(56px,6.5vw,112px)]">
            Secrets as Names Only
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[48ch] flex-col gap-4 text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            <p>
              KubeiQ never reads the value of a Secret. The read-only role leaves Secrets out entirely
            </p>
            <p>
              If you connect a cluster with a kubeconfig that can read Secrets, Cluster Manager asks
              Kubernetes for their names and metadata only, so the values never reach KubeiQ
            </p>
          </div>
        </div>
      </section>

      <FeatureRows
        title="Masked Before a Model Sees It"
        intro={
          <>
            Logs, events, statuses and config pass through one masking step before they are stored, shown
            or sent to a model. The rules are broad on purpose: masking too much costs a little context,
            masking too little leaks a credential.{" "}
            <a href={REDACTION_URL} className={inline}>
              Read the rules
            </a>
          </>
        }
        rows={REDACTED}
      />

      <FeatureRows
        title="What Reaches the Model"
        intro="You choose the model and the provider, and you can run without one"
        rows={MODEL}
      />

      <section data-reveal className="frame grid gap-10 pt-[clamp(96px,12vw,200px)] md:grid-cols-12 md:gap-6">
        <div className="flex flex-col gap-5 md:col-span-5">
          <h2 data-rise className={h2}>
            Changes Are Off by Default
          </h2>
          <p data-rise style={rise(1)} className="max-w-[44ch] text-lg leading-relaxed">
            A fresh install cannot change a cluster. Three things have to be true first: an admin turns
            cluster changes on in Settings, KubeiQ&apos;s access to that cluster allows changes (the connect
            command only adds this when you ask for it), and the person is an admin or an editor of that
            project
          </p>
          <p data-rise style={rise(2)} className="max-w-[44ch] text-lg leading-relaxed">
            Then each change asks for a confirmation in the app, and a cluster labelled production asks
            for its name
          </p>
          <p data-rise style={rise(2)} className="max-w-[44ch] text-lg leading-relaxed">
            One thing can run without a click: five kinds of fix that rules know exactly, if an admin allows
            each kind for a project. They are in Preview, off by default, and nothing an AI model suggests runs
            that way.{" "}
            <a href={guide("automatic-fixes")} className={inline}>
              Read the conditions
            </a>
          </p>
        </div>
        <div className="flex flex-col gap-5 md:col-span-6 md:col-start-7">
          <h2 data-rise className={h2}>
            The Activity Log
          </h2>
          <p data-rise style={rise(1)} className="max-w-[44ch] text-lg leading-relaxed">
            Sign-ins, every cluster change, every terminal session and file download, and every attempt
            that was refused are recorded with who, what and when. The log can be filtered by action, user,
            cluster and text
          </p>
          <p data-rise style={rise(2)} className="max-w-[44ch] text-lg leading-relaxed">
            Viewing and searching the log is part of the free core. Exporting it and setting how long it
            is kept belong to the Enterprise plan
          </p>
        </div>
      </section>

      <FeatureRows
        title="Around the Edges"
        intro="Smaller rules that close the usual side doors"
        rows={HARDENING}
      />

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-field text-field-ink">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className="text-[13vw] font-extrabold leading-[0.9] tracking-[-0.045em] md:col-span-6 md:text-[clamp(56px,6.5vw,112px)]">
            Report a Vulnerability
          </h2>
          <div data-rise style={rise(1)} className="flex flex-col items-start gap-6 md:col-span-5 md:col-start-8 md:self-end">
            <p className="max-w-[44ch] text-lg font-medium leading-relaxed">
              Found a way around any of this? The security policy in the repository says how to report it
              privately. Please do not open a public issue for it
            </p>
            <Action href={SECURITY_POLICY_URL} tone="ink" className="w-full sm:w-auto">
              Read the Security Policy
            </Action>
          </div>
        </div>
      </section>

      <InstallBand />
    </>
  );
}
