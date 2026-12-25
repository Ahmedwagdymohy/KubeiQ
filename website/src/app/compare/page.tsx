import type { ReactNode } from "react";

import { Screen } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { DataTable, Mark } from "@/components/table";
import { rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { GITHUB_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "What KubeiQ Does and Does Not Do",
  description:
    "A plain list of what KubeiQ does today, what is planned and what it does not do, so you can tell whether it fits before you install it.",
  path: "/compare",
});

type Row = { name: string; state: "yes" | "planned" | "no"; note: ReactNode };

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
      { name: "Applying a fix for you", state: "no", note: "KubeiQ gives you the command. You run it" },
      { name: "What changed before a failure", state: "no", note: "Timeline shows the events around a failure" },
      { name: "Taking in alerts from other tools", state: "no", note: "KubeiQ sends alerts and does not receive them" },
      { name: "Incident reports as PDF, Markdown or a Slack message", state: "yes", note: "For an investigation or one issue. A public link for people without an account is not there yet" },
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
      { name: "Several clusters in one place", state: "yes", note: "3 on the free plan" },
      { name: "Port-forward", state: "no", note: "Use kubectl for this" },
      { name: "Helm releases", state: "no", note: "KubeiQ shows the objects a release created, not the release" },
      { name: "Cost and rightsizing advice", state: "no", note: "Pod Distribution shows usage and balance, not cost" },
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
      { name: "A Helm chart to run KubeiQ in a cluster", state: "yes", note: "It connects the cluster it runs in by itself, read-only" },
      { name: "A hosted service", state: "planned", note: "Managed hosting is planned for the Enterprise plan" },
    ],
  },
  {
    title: "People and Access",
    intro: "Who can sign in and what they can do",
    rows: [
      { name: "Users, projects, viewers and editors", state: "yes", note: "3 users and 1 project on the free plan" },
      { name: "Sign in with Google", state: "yes", note: "Invite only: an admin allows each email" },
      { name: "Activity log with search", state: "yes", note: "Sign-ins, changes and refused attempts" },
      { name: "Custom roles", state: "planned", note: "Planned for the Pro plan" },
      { name: "SSO with OIDC, LDAP and SAML", state: "planned", note: "Planned for the Enterprise plan" },
      { name: "Audit export and retention", state: "planned", note: "Planned for the Enterprise plan" },
      { name: "AI keys per team", state: "planned", note: "Planned for the Enterprise plan" },
      { name: "Two-factor sign-in", state: "no", note: "Sign in with Google uses the protection on your Google account" },
    ],
  },
  {
    title: "Other Ways In",
    intro: "Using KubeiQ from outside its own app",
    rows: [
      { name: "MCP server", state: "no", note: "Not in this release" },
      { name: "Personal API tokens", state: "no", note: "Not in this release" },
      { name: "kubectl plugin", state: "no", note: "Not in this release" },
    ],
  },
];

const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";

export default function ComparePage() {
  return (
    <>
      <FieldHero
        lines={["Plain", "Answers"]}
        shape="screen"
        sentence="What KubeiQ does today, what is planned and what it does not do, so you can tell whether it fits before you install it"
        figure={
          <Screen
            dark="/screens/fact-open.jpg"
            alt="The KubeiQ Overview with the cluster ledger and the failing workloads"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      />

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
                cells: [row.name, <Mark key="m" tone={row.state} />, <span key="n" className="text-muted">{row.note}</span>],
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
              Every line is about KubeiQ only. Yes means it is in the release you install today. Planned
              means it is intended for a paid plan and has no date. No means it is not there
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
