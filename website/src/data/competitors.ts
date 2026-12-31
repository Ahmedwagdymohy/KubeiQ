/**
 * What the comparison pages say about other tools. Rules for this file:
 *
 * - Only facts someone read on the tool's own page (or its marketplace listing), with the source
 *   listed and the date it was read. Nothing from a search summary or from another vendor's
 *   comparison page.
 * - Never claim that a tool lacks something because we did not see it. Say what its page says, or
 *   leave the row out.
 * - Every "No" in a KubeiQ cell must be true of the release this site describes. Check this file
 *   before every release (see RELEASE_TAG in lib/site.ts).
 */
export const CHECKED = "December 2026";

export type Row = { topic: string; kubeiq: string; other: string };

export type Competitor = {
  slug: string;
  /** As written in headings: "Lens", "HolmesGPT". */
  name: string;
  /** One line under the name on the hub. */
  kind: string;
  /** The first lines of the page: the difference in plain words. */
  summary: string[];
  rows: Row[];
  /** Honest reasons to pick the other tool. */
  pickOther: string[];
  pickKubeiq: string[];
  sources: { label: string; href: string }[];
};

/** What KubeiQ does not do today, said on every comparison page where it matters. */
const GAPS = {
  desktop: "No. KubeiQ is a web app on a server you run",
  helm: "Reads releases: status, revisions and objects. It does not install or upgrade them",
  metrics: "CPU, memory, throttling and restarts over time, from a Prometheus you connect. No custom charts",
  gitops: "Shows the Flux app and commit behind a workload. It does not sync. Tested against stand-ins",
  pullRequest: "In Preview, on GitHub and GitLab. Tested against stand-ins, not yet the real services",
  chat: "Alerts to Slack, Microsoft Teams, Discord, Telegram, email or a webhook. A bot for Slack and Teams is in Preview",
  sources: "The Kubernetes API, Prometheus, three log stores, Argo CD, Flux, GitHub, GitLab, and MCP servers an admin allows. Several are in Preview, and it is far fewer than HolmesGPT",
  cost: "In Preview: estimates from list prices, your own price sheet or OpenCost",
};

export const COMPETITORS: Competitor[] = [
  {
    slug: "lens",
    name: "Lens",
    kind: "A desktop Kubernetes IDE, proprietary, priced per seat",
    summary: [
      "Lens is a desktop app with paid plans per seat. KubeiQ is a web app a whole team signs in to, and its main job is telling you why a workload fails.",
      "If you want a polished desktop browser that installs Helm charts and has Prometheus charts built in, Lens does more. If you want root causes, a shared server and AI with your own key in the free plan, that is KubeiQ.",
    ],
    rows: [
      { topic: "License", kubeiq: "Apache-2.0 core, with a commercial part for Pro and Enterprise features", other: "Proprietary" },
      { topic: "Form", kubeiq: "Web app on your own server, shared by the team", other: "Desktop app" },
      {
        topic: "Price",
        kubeiq: "Free for any number of users. Pro is one flat price per installation",
        other: "Paid plans are listed at $25 to $30 a seat (Plus, Pro) and $50 to $60 a seat (Enterprise)",
      },
      {
        topic: "Who may use the free plan",
        kubeiq: "Anyone. The limits are 1 project and 5 clusters",
        other: "Organizations above $10M in revenue or funding must pay",
      },
      { topic: "AI help", kubeiq: "In the free core, with your own model or a local one. Known failures need no model", other: "In paid plans" },
      { topic: "MCP server", kubeiq: "In the free core. It reads, and may propose a change that a person approves", other: "In paid plans" },
      { topic: "Security scans", kubeiq: "In the free core: Trivy and Kubescape in one ranked list", other: "Security Center, in paid plans" },
      { topic: "Helm", kubeiq: GAPS.helm, other: "Yes" },
      { topic: "Prometheus metrics", kubeiq: GAPS.metrics, other: "Yes" },
      { topic: "Desktop app", kubeiq: GAPS.desktop, other: "Yes" },
    ],
    pickOther: [
      "You want a desktop app that uses the kubeconfig already on your laptop",
      "You install and upgrade Helm charts from the tool",
      "You want full Prometheus charts next to each resource",
    ],
    pickKubeiq: [
      "You want to know why a workload fails, with the evidence and the fix command",
      "The team needs one shared place with sign-in, projects and an activity log",
      "You want AI and MCP with your own key and no per-seat price",
    ],
    sources: [{ label: "Lens pricing page", href: "https://lenshq.io/pricing" }],
  },
  {
    slug: "headlamp",
    name: "Headlamp",
    kind: "The Kubernetes project's own open source dashboard",
    summary: [
      "Headlamp is a free, Apache-2.0 dashboard from the Kubernetes project, and the named successor of the Kubernetes Dashboard, which was archived on 21 January 2026. It is a very good browser, and it grows through plugins.",
      "KubeiQ's Cluster Map reuses Headlamp's map logic, with credit. What KubeiQ adds is the diagnosis: root cause, evidence and fix command, scheduled scans with alerts, and security scanning, in the same install.",
    ],
    rows: [
      { topic: "License", kubeiq: "Apache-2.0 core, with a commercial part for Pro and Enterprise features", other: "Apache-2.0, all of it" },
      { topic: "Price and limits", kubeiq: "Free for any number of users, 1 project and 5 clusters. Pro lifts the limits", other: "Free, with no limits" },
      { topic: "Form", kubeiq: "Web app on your own server or in the cluster", other: "Desktop app, or in the cluster" },
      { topic: "Sign-in for a team", kubeiq: "Users, projects, viewers and editors, Google sign-in, two-factor", other: "OIDC" },
      { topic: "Relationship map", kubeiq: "Yes, with health from its own checks", other: "Yes" },
      { topic: "Root cause and fix command", kubeiq: "Yes, with no AI model for known failures", other: "A dashboard for state and events. No root cause feature on the pages we read" },
      { topic: "AI", kubeiq: "Investigations and an assistant, with your own model", other: "An AI Assistant plugin (Kubernetes blog, August 2025)" },
      { topic: "Flux", kubeiq: GAPS.gitops, other: "A Flux plugin" },
      { topic: "Prometheus metrics", kubeiq: GAPS.metrics, other: "A plugin" },
      { topic: "Extending it", kubeiq: "Detector packs in YAML, an API and an MCP server. No plugin system", other: "A plugin system" },
    ],
    pickOther: [
      "You want a free dashboard with no limits at all and a fully open license",
      "You want to extend the dashboard with your own plugins",
      "You use Flux and want to work with it from the dashboard",
    ],
    pickKubeiq: [
      "You want the tool to tell you why a workload fails, not only show that it does",
      "You want scheduled scans and alerts that carry the cause and the fix",
      "You want security scans and compliance in the same install",
    ],
    sources: [
      { label: "Headlamp in 2025: project highlights (Kubernetes blog)", href: "https://www.kubernetes.io/blog/2026/01/22/headlamp-in-2025-project-highlights/" },
      { label: "Introducing Headlamp AI Assistant (Kubernetes blog)", href: "https://kubernetes.io/blog/2025/08/07/introducing-headlamp-ai-assistant" },
    ],
  },
  {
    slug: "holmesgpt",
    name: "HolmesGPT",
    kind: "An open source AI investigation engine, and the platform built on it",
    summary: [
      "HolmesGPT is an Apache-2.0 AI agent for investigating incidents, and a CNCF project. Robusta sells a platform on top of it, as SaaS, in your VPC or self-hosted. It reads far more data sources than KubeiQ does, about 45 toolsets, and it can open a fix as a pull request.",
      "KubeiQ is a whole product with a web app: it names known failures with no model at all, and it brings the map, the cluster browser and security scans in the same install.",
    ],
    rows: [
      { topic: "License", kubeiq: "Apache-2.0 core, with a commercial part for Pro and Enterprise features", other: "HolmesGPT is Apache-2.0. Robusta's platform is commercial" },
      { topic: "Where it runs", kubeiq: "On your own server", other: "HolmesGPT where you run it. Robusta as SaaS, in your VPC or self-hosted" },
      { topic: "Price", kubeiq: "Free. Pro is one flat price per installation", other: "HolmesGPT is free. Robusta does not publish a price" },
      { topic: "Without an AI model", kubeiq: "Known failures get a root cause and a fix command from rules", other: "HolmesGPT is an AI agent: it works through a model" },
      { topic: "Model", kubeiq: "Any provider, a local model, or none", other: "Your own key and your own models" },
      { topic: "Data sources", kubeiq: GAPS.sources, other: "About 45 toolsets" },
      { topic: "Chat", kubeiq: GAPS.chat, other: "A Slack bot" },
      { topic: "Fix as a pull request", kubeiq: GAPS.pullRequest, other: "Yes, through GitHub" },
      { topic: "Changing the cluster", kubeiq: "Apply Fix after a review, with undo. Off until an admin turns it on", other: "A remediation toolset you opt in to" },
      { topic: "MCP", kubeiq: "Both: other AI tools read its diagnosis, and it reads MCP servers an admin allows", other: "A client: it uses MCP servers as data sources" },
      { topic: "Map, cluster browser and security scans", kubeiq: "In the same install", other: "HolmesGPT is an investigation engine, not a cluster browser" },
    ],
    pickOther: [
      "Your evidence lives in many systems: metrics, logs, traces, tickets. HolmesGPT reads far more of them",
      "You want fixes as pull requests, or a Slack bot. KubeiQ has both only in Preview",
    ],
    pickKubeiq: [
      "You want answers for common failures with no model and no model bill",
      "You want one install with a web app the team signs in to",
      "You also need the map, the cluster browser and security scans",
    ],
    sources: [
      { label: "HolmesGPT on GitHub", href: "https://github.com/HolmesGPT/holmesgpt" },
      { label: "Robusta pricing page", href: "https://home.robusta.dev/pricing" },
    ],
  },
  {
    slug: "komodor",
    name: "Komodor",
    kind: "A closed source SaaS platform for Kubernetes operations",
    summary: [
      "Komodor is a commercial SaaS platform with an agent in your clusters, sold by quote. It covers more ground than KubeiQ, with right-sizing that can apply itself, and it is run for you.",
      "KubeiQ is open source and runs on your own server, with a public price. It suits a team that wants to read the code, keep its data and start today without a sales call.",
    ],
    rows: [
      { topic: "License", kubeiq: "Apache-2.0 core, with a commercial part for Pro and Enterprise features", other: "Closed source" },
      { topic: "Where it runs", kubeiq: "On your own server. A hosted version is planned", other: "SaaS, with an agent in your clusters" },
      {
        topic: "Price",
        kubeiq: "Free. Pro is one flat price per installation, shown on the pricing page",
        other: "By quote. Its AWS Marketplace listing shows $150,000 a year for the first 1,000 vCPUs",
      },
      { topic: "Cost per namespace and workload", kubeiq: GAPS.cost, other: "Yes" },
      { topic: "Right-sizing", kubeiq: "In Preview: a recommendation per container. You review and apply it, and it is put back if pods fail", other: "Yes, with automated apply" },
      { topic: "Root cause with no AI model", kubeiq: "Yes, from rules, for known failures", other: "Not stated on the pages we read" },
      { topic: "Your own or a local model", kubeiq: "Yes", other: "Not stated on the pages we read" },
    ],
    pickOther: [
      "You want a vendor to run the platform and support it",
      "You want right-sizing that applies itself. KubeiQ's is in Preview and asks first",
      "You have the budget and the procurement path for an enterprise contract",
    ],
    pickKubeiq: [
      "You want to self-host, read the code and keep your data on your own server",
      "You want a price you can see, and a free plan that is useful",
      "You want to choose the AI model, or use none",
    ],
    sources: [
      { label: "Komodor on AWS Marketplace", href: "https://aws.amazon.com/marketplace/pp/prodview-d32vxllvsjbj6" },
    ],
  },
];

export const competitor = (slug: string) => COMPETITORS.find((c) => c.slug === slug);
