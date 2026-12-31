import type { ComponentType } from "react";

import { CoinIcon, ManagerIcon, MapIcon, ShieldIcon, StethoscopeIcon, UpgradeIcon } from "@/components/icons";

/** Where the site is served. kubeiq.pages.dev shows the same site. */
export const SITE_URL = "https://kubeiq.wagdy.tech";
export const SITE_NAME = "KubeiQ";
export const SITE_DESCRIPTION =
  "Open source, self-hosted AI for Kubernetes. KubeiQ finds why workloads fail and gives you the commands to fix them, read-only by default, with or without an AI model.";

export const GITHUB_URL = "https://github.com/Ahmedwagdymohy/KubeiQ";
export const DOCS_URL = `${GITHUB_URL}/tree/main/docs/user`;
export const LICENSE_URL = `${GITHUB_URL}/blob/main/LICENSE`;
export const SECURITY_POLICY_URL = `${GITHUB_URL}/blob/main/SECURITY.md`;
export const EXAMPLES_URL = `${GITHUB_URL}/tree/main/examples/broken-workloads`;
/** Where KubeiQ has actually run, and what nobody has tried on the real service yet. */
export const VERIFIED_URL = `${GITHUB_URL}/blob/main/docs/user/verified-environments.md`;
/** One page of the user guide, by file name. */
export const guide = (page: string) => `${GITHUB_URL}/blob/main/docs/user/${page}.md`;
export const READONLY_ROLE_URL = `${GITHUB_URL}/blob/main/deploy/rbac/kubeiq-readonly.yaml`;

/**
 * The three things only the founder can supply, read when the site is built (see website/.env.example
 * and docs/adr/0090). Each one is optional and the site works without it:
 *
 * - NEXT_PUBLIC_KUBEIQ_CHECKOUT_URL: where "Buy Pro" leads (the checkout page of the payment provider).
 *   Unset: the button says "Ask for a License" and opens the contact form.
 * - NEXT_PUBLIC_KUBEIQ_FORM_ENDPOINT: an address that accepts a JSON POST from the waitlist and contact
 *   forms. Unset: the forms open the visitor's own email program, or the GitHub form below.
 * - NEXT_PUBLIC_KUBEIQ_CONTACT_EMAIL: the address those emails go to. Unset: the GitHub form.
 */
const env = (value: string | undefined) => {
  const v = (value ?? "").trim();
  return v === "" ? null : v;
};
const httpsOnly = (value: string | null) => (value && /^https:\/\//.test(value) ? value : null);

export const CHECKOUT_URL = httpsOnly(env(process.env.NEXT_PUBLIC_KUBEIQ_CHECKOUT_URL));
/**
 * True once Pro can be bought. Until then no license key is accepted and the published images do not
 * contain the paid features, so no page may say that they are in the release you install.
 */
export const ON_SALE = CHECKOUT_URL !== null;
export const FORM_ENDPOINT = httpsOnly(env(process.env.NEXT_PUBLIC_KUBEIQ_FORM_ENDPOINT));
const email = env(process.env.NEXT_PUBLIC_KUBEIQ_CONTACT_EMAIL);
export const CONTACT_EMAIL = email && /^[^\s@<>"]+@[^\s@<>"]+\.[^\s@<>"]+$/.test(email) ? email : null;

/**
 * The public fallback for both forms: a GitHub issue form (.github/ISSUE_TEMPLATE/waitlist.yml).
 * What is written there is public, and the forms say so. The app links to /pricing#waitlist.
 */
export const WAITLIST_URL = `${GITHUB_URL}/issues/new?template=waitlist.yml`;

/** The plans (founder decision 2026-12-31). Change them here; every page reads these. */
export const FREE_LIMITS = { projects: 1, clusters: 5 };
/** Pro lifts the project limit and raises the cluster limit (docs/plans.md is the product's own list). */
export const PRO_LIMITS = { clusters: 25 };
export const PRO_PRICE = 30;

/** The release this site describes, as a git tag: used to show how to pin a version. */
export const RELEASE_TAG = "v0.6.0";

/** The one install command. Every "Get Started" leads to /install, which shows this. */
export const INSTALL_COMMAND =
  "curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh";

/** The same platform inside a Kubernetes cluster (deploy/helm/kubeiq, docs/user/helm.md). */
export const HELM_COMMAND =
  "helm install kubeiq oci://ghcr.io/ahmedwagdymohy/charts/kubeiq --namespace kubeiq-system --create-namespace";

/** Removes everything the installer set up, and nothing else (it asks first). */
export const UNINSTALL_COMMAND =
  "curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/uninstall.sh | sh";

/** The published connect script, for a cluster that cannot reach KubeiQ: it prints a kubeconfig. */
export const CONNECT_SCRIPT_URL = "https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh";

/** The broken workloads in examples/broken-workloads that every release is tested against. */
export const EXAMPLE_COUNT = 18;

export type Product = {
  slug: string;
  name: string;
  description: string;
  icon: ComponentType<{ width?: number; height?: number }>;
  /** New and not yet tried on enough real clusters. The app marks it the same way. */
  preview?: boolean;
};

/** Every product ships in the same install (ADR 0006). Add new products here and give them a page. */
export const PRODUCTS: Product[] = [
  {
    slug: "doctor",
    name: "Cluster Doctor",
    description: "Find out why workloads fail and how to fix them",
    icon: StethoscopeIcon,
  },
  {
    slug: "map",
    name: "Cluster Map",
    description: "See every resource, how it connects and what is unhealthy",
    icon: MapIcon,
  },
  {
    slug: "manager",
    name: "Cluster Manager",
    description: "Browse every resource, edit YAML, read logs and open a terminal",
    icon: ManagerIcon,
  },
  {
    slug: "security",
    name: "Cluster Security",
    description: "Misconfigurations, vulnerable images and compliance, with fixes",
    icon: ShieldIcon,
  },
  {
    slug: "cost",
    name: "Cluster Cost",
    description: "What a cluster costs a month, who is charged and what is wasted",
    icon: CoinIcon,
    preview: true,
  },
  {
    slug: "upgrades",
    name: "Upgrade Advisor",
    description: "What blocks the next Kubernetes version, before you upgrade",
    icon: UpgradeIcon,
    preview: true,
  },
];

export type NavLink = { href: string; label: string };

/** Pages besides the products, in the order the header and the phone menu show them. */
export const PAGES: NavLink[] = [
  { href: "/pricing", label: "Pricing" },
  { href: "/security", label: "Security" },
  { href: "/scorecard", label: "Scorecard" },
  { href: "/compare", label: "Compare" },
  { href: "/cloud", label: "KubeiQ Cloud" },
  { href: "/changelog", label: "Changelog" },
  { href: "/install", label: "Install" },
];

/** The tools KubeiQ is compared with, one page each under /compare. Facts live in data/competitors.ts. */
export const COMPARED = ["lens", "headlamp", "holmesgpt", "komodor"] as const;

/** Every page of the site, for the sitemap. */
export const ROUTES = [
  "/",
  ...PRODUCTS.map((p) => `/products/${p.slug}`),
  ...PAGES.map((p) => p.href),
  ...COMPARED.map((slug) => `/compare/${slug}`),
  "/contact",
];

/** The one archival picture on the site: the chart under the product screenshots on the home page. */
export const PICTURE_CREDITS = [
  {
    title: "Admiralty Chart No 2613, Cape Levi to Fecamp",
    creator: "United Kingdom Hydrographic Office, 1894",
    page: "https://commons.wikimedia.org/wiki/File:Admiralty_Chart_No_2613_France_N._Coast_Sheet_XI_Cape_Levi_to_Fecamp,_Published_1894.jpg",
  },
];
