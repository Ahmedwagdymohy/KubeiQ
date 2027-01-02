import type { ReactNode } from "react";

import { Screen } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { DataTable, Mark } from "@/components/table";
import Link from "next/link";

import { rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { CHECKED, COMPETITORS } from "@/data/competitors";
import { FREE_LIMITS, GITHUB_URL, ON_SALE, VERIFIED_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Compared With Lens, Headlamp, HolmesGPT and Komodor",
  description:
    "A plain list of what KubeiQ does today, what is planned and what it does not do, and honest side-by-side pages with Lens, Headlamp, HolmesGPT and Komodor.",
  path: "/compare",
  share: "compare",
});

/** `mark` replaces the word beside the mark, where Yes, Planned or No would say too much. */
type Row = { name: string; state: "yes" | "planned" | "no"; mark?: string; note: ReactNode };

const preview = { state: "yes", mark: "Preview" } as const;
/** Built, but in a plan nobody can buy yet. */
const paid = ON_SALE ? ({ state: "yes" } as const) : ({ state: "planned", mark: "Not on sale yet" } as const);

/** Statements about KubeiQ only. Yes means it is in the release you install today. */
const GROUPS: { title: string; intro: string; rows: Row[] }[] = [
  {
    title: "Finding Out Why",
    intro: "What happens when a workload fails",
    rows: [
      { name: "Root cause and fix command with no AI model", state: "yes", note: "Rules recognize known failures and fill the command from your cluster" },
      { name: "Proof under every root cause", state: "yes", note: "The log line, event or field, linked to the object" },
      { name: "Deeper investigation with an AI model", state: "yes", note: "Any provider through LiteLLM, or a local model with Ollama" },
      { name: "Scheduled scans with incident history", state: "yes", note: "Watch: open, resolved and back again, every 5 minutes by default" },
      { name: "Alerts with the root cause and the fix", state: "yes", note: "Slack, Microsoft Teams, Discord, Telegram, email or a signed webhook" },
      { name: "An assistant for the cluster", state: "yes", note: "Read-only, inside the namespaces you may read. Needs a model" },
      { name: "Applying a fix for you", state: "yes", note: "For fixes its rules know exactly, after you review them, with undo for 24 hours. Off until an admin turns cluster changes on" },
      { name: "Applying a fix without a click", ...preview, note: "Five kinds its rules know exactly. Off by default, checked after, put back if it did not help. Never an image tag, never from a model" },
      { name: "A fix as a pull request", ...preview, note: "On GitHub or GitLab. A person merges it. Tested against stand-ins" },
      { name: "Metrics as evidence", state: "yes", note: "From Prometheus, or a source with the same API. Throttled CPU and memory before a kill" },
      { name: "Logs of pods that are gone", ...preview, note: "From Loki, Elasticsearch or OpenSearch. Tested against stand-ins" },
      { name: "Your own rules and runbooks", state: "yes", note: "Detector packs in YAML, and your team's steps beside the diagnosis" },
      { name: "What changed before a failure", state: "yes", note: "The rollout, ConfigMap edit, scaling or node change that came just before, and how to undo it" },
      { name: "Remembering how a problem ended before", state: "yes", note: "Team Memory: how often it came back and what fixed it" },
      { name: "Taking in alerts from other tools", state: "yes", note: "Alertmanager, Grafana, PagerDuty, Opsgenie and four more. Tested against stand-ins" },
      { name: "Incident reports as PDF, Markdown or a Slack message", state: "yes", note: "For an investigation or one issue. Public links for people without an account are off until an admin allows them" },
    ],
  },
  {
    title: "Working in the Cluster",
    intro: "What you can see and do once a cluster is connected",
    rows: [
      { name: "A map of resources and how they connect", state: "yes", note: "Health from the same checks Cluster Doctor uses" },
      { name: "Every resource kind, custom resources included", state: "yes", note: "Live tables, YAML, events and logs" },
      { name: "Editing YAML with a diff", state: "yes", note: "Off until an admin turns cluster changes on" },
      { name: "Terminal and files in a container", state: "yes", note: "Off until an admin turns cluster changes on. Every session is recorded" },
      { name: "Scale, restart, delete, cordon and drain", state: "yes", note: "Off until an admin turns cluster changes on. Each one is confirmed" },
      { name: "Several clusters in one place", state: "yes", note: `${FREE_LIMITS.clusters} on the free plan` },
      { name: "What a change affects, before you confirm it", state: "yes", note: "Blast Radius: Services, pods, disruption budgets and volume claims" },
      { name: "Port-forward", state: "yes", note: "KubeiQ gives you the ready kubectl command. You run it" },
      { name: "Helm releases", state: "yes", note: "Status, revisions and objects, with the commands for a stuck release. Values are never read" },
      { name: "Argo CD and Flux", state: "yes", note: "Which app and which commit delivered a workload. KubeiQ does not sync. Tested against stand-ins" },
      { name: "Search and compare across clusters", state: "yes", note: "Fleet: versions and add-ons, one search, and how a namespace differs" },
      { name: "Cost and right-sizing", ...preview, note: "Estimates from list prices, your own price sheet or OpenCost. Not your cloud bill" },
      { name: "What blocks a Kubernetes upgrade", ...preview, note: "Removed API versions, old nodes and add-ons, with what could not be checked" },
    ],
  },
  {
    title: "Checking Security",
    intro: "What Cluster Security looks at",
    rows: [
      { name: "Risky settings and permissions", state: "yes", note: "From Trivy and Kubescape, merged into one ranked list" },
      { name: "Known vulnerabilities in images", state: "yes", note: "Private registries included, with a login you save" },
      { name: "NSA-CISA, MITRE ATT&CK and CIS compliance", state: "yes", note: "Checks on the nodes themselves need kube-bench, which you install" },
      { name: "Scheduled scans and what is new since the last one", state: "yes", note: "Every few hours, daily or weekly for each cluster" },
      { name: "Checking manifests before they reach a cluster", state: "yes", note: "Kubernetes YAML, Helm charts and Terraform" },
      { name: "Runtime alerts", state: "yes", note: "From Falco, which you install" },
      { name: "Accepted risks with an end date", state: "yes", note: "With a reason. They come back when the date passes" },
      { name: "Image signatures, SBOM and OpenVEX", ...preview, note: "Checked against the signers you name" },
      { name: "What AI agents in the cluster can reach", ...preview, note: "Agents, MCP servers and model servers" },
      { name: "Blocking a deployment", state: "no", note: "KubeiQ drafts Kyverno and Kubernetes policies as files. It does not enforce them" },
    ],
  },
  {
    title: "Installing and Connecting",
    intro: "Where KubeiQ runs and how it reaches a cluster",
    rows: [
      { name: "Self-hosted with one command", state: "yes", note: "Docker Compose on a laptop or a server" },
      { name: "HTTPS with your own domain", state: "yes", note: "Set a domain and the proxy gets the certificate by itself" },
      { name: "One command to connect any cluster", state: "yes", note: "A read-only service account with no access to Secrets" },
      { name: "GKE through the machine's Google identity", state: "yes", note: "When KubeiQ runs on a Google Cloud VM. No key is stored" },
      { name: "EKS and AKS through a cloud identity", state: "yes", note: "When KubeiQ runs in AWS or Azure. AKS needs Microsoft Entra ID. No key is stored" },
      { name: "Private clusters KubeiQ cannot reach", state: "yes", note: "An agent in the cluster connects out to KubeiQ. No open port, no stored credentials" },
      { name: "A Helm chart to run KubeiQ in a cluster", state: "yes", note: "Every product in one pod. Run on kind so far, not yet on GKE, EKS or AKS" },
      { name: "A hosted service", state: "planned", note: "KubeiQ Cloud is planned and has a waitlist" },
    ],
  },
  {
    title: "People and Access",
    intro: "Who can sign in and what they can do",
    rows: [
      { name: "Users, projects, viewers and editors", state: "yes", note: `Any number of users and ${FREE_LIMITS.projects} project on the free plan` },
      { name: "Sign in with Google", state: "yes", note: "Invite only: an admin allows each email" },
      { name: "Activity log with search", state: "yes", note: "Sign-ins, changes and refused attempts" },
      { name: "Custom roles", ...paid, note: "With the Pro plan" },
      { name: "Company sign-in with OIDC", state: "yes", note: "One provider on the free plan" },
      { name: "Company sign-in with SAML and LDAP", ...paid, note: "With the Pro plan. Tested against stand-ins, not yet against a real provider" },
      { name: "Activity export, retention and live stream", ...paid, note: "With the Enterprise plan" },
      { name: "Evidence packs for NIS2, DORA and the CRA", ...paid, note: "With the Enterprise plan. A mapping to evidence, never a statement that you comply" },
      { name: "AI keys per team", state: "planned", note: "Not built yet" },
      { name: "Two-factor sign-in", state: "yes", note: "An authenticator app and backup codes. An admin can require it for everyone with a password" },
    ],
  },
  {
    title: "Other Ways In",
    intro: "Using KubeiQ from outside its own app",
    rows: [
      { name: "MCP server", state: "yes", note: "Claude Code, Cursor and other AI tools can investigate and read, inside your own access. They may propose a change, and a person approves it in KubeiQ" },
      { name: "Personal API tokens", state: "yes", note: "Read-only, with an end date. Revoke them at any time" },
      { name: "A command line and kubectl plugin", state: "yes", note: "The same diagnosis in a terminal or a pipeline, as text or JSON" },
      { name: "A chat bot", ...preview, note: "/kubeiq diagnose in Slack and Microsoft Teams. Not yet tried in a real workspace" },
    ],
  },
];

const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";

export default function ComparePage() {
  return (
    <>
      <FieldHero
        lines={["Plain", "Answers"]}
        size="title"
        shape="screen"
        sentence="What KubeiQ does today, what is planned and what it does not do, so you can tell whether it fits before you install it"
        figure={
          <Screen
            dark="/screens/overview-dark.webp"
            light="/screens/overview-light.webp"
            alt="The KubeiQ Overview of a cluster with its failing workloads and why each one fails"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      />

      <section data-reveal className="frame flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            Side by Side
          </h2>
          <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            KubeiQ next to four tools people ask about, with what each of them does better. Facts about
            them come from their own pages, read in {CHECKED}
          </p>
        </div>
        <ul className="flex flex-col">
          {COMPETITORS.map((c, i) => (
            <li key={c.slug} data-rise style={rise(i + 2)}>
              <Link
                href={`/compare/${c.slug}`}
                className={`bleed group grid items-baseline gap-2 py-7 md:grid-cols-12 md:gap-6 md:py-9 ${i % 2 === 0 ? "bg-surface" : ""} hover:bg-surface-2`}
              >
                <span className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em] md:col-span-6">
                  KubeiQ and {c.name}
                </span>
                <span className="max-w-[46ch] text-lg leading-relaxed text-muted md:col-span-5 md:col-start-8">
                  {c.kind}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      </section>

      {GROUPS.map((group) => (
        <section key={group.title} data-reveal className="frame flex flex-col gap-10 pt-[clamp(96px,12vw,200px)]">
          <div className="grid gap-5 md:grid-cols-12">
            <h2 data-rise className={`${h2} md:col-span-6`}>
              {group.title}
            </h2>
            <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
              {group.intro}
            </p>
          </div>
          <div data-rise style={rise(2)}>
            <DataTable
              caption={group.title}
              hint="Swipe the table sideways for the notes"
              head={["Capability", "In KubeiQ", "Good to Know"]}
              rows={group.rows.map((row) => ({
                key: row.name,
                cells: [row.name, <Mark key="m" tone={row.state}>{row.mark}</Mark>, <span key="n" className="text-muted">{row.note}</span>],
              }))}
            />
          </div>
        </section>
      ))}

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className={`${h2} md:col-span-5`}>
            About This List
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[56ch] flex-col gap-4 text-lg leading-relaxed md:col-span-6 md:col-start-7">
            <p>
              Every line is about KubeiQ only. Yes means it is in the release you install today. Preview
              means it is there, new, and little tried on real clusters. Planned means it is intended and has
              no date. No means it is not there
            </p>
            <p>
              Tested against stand-ins means nobody has recorded a run with the real service yet.{" "}
              <a href={VERIFIED_URL} className="font-semibold underline decoration-2 underline-offset-4">
                Verified Environments
              </a>{" "}
              lists where KubeiQ has run
            </p>
            <p>
              Missing something you need?{" "}
              <a href={`${GITHUB_URL}/issues`} className="font-semibold underline decoration-2 underline-offset-4">
                Open an issue
              </a>{" "}
              and say what for
            </p>
          </div>
        </div>
      </section>

      <InstallBand />
    </>
  );
}
