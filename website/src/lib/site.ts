import type { ComponentType } from "react";

import { ManagerIcon, MapIcon, ShieldIcon, StethoscopeIcon } from "@/components/icons";

/** Where the site is served. Change it here when the real domain is ready. */
export const SITE_URL = "https://kubeiq.pages.dev";
export const SITE_NAME = "KubeiQ";
export const SITE_DESCRIPTION =
  "Open source, self-hosted AI for Kubernetes. KubeiQ finds why workloads fail and gives you the commands to fix them, read-only by default, with or without an AI model.";

/** Where the site is served. Change it here when the real domain is ready. */
export const SITE_URL = "https://kubeiq.pages.dev";
export const SITE_NAME = "KubeiQ";
export const SITE_DESCRIPTION =
  "Open source, self-hosted AI for Kubernetes. KubeiQ finds why workloads fail and gives you the commands to fix them, read-only by default, with or without an AI model.";

export const GITHUB_URL = "https://github.com/Ahmedwagdymohy/KubeiQ";
export const DOCS_URL = `${GITHUB_URL}/tree/main/docs/user`;
export const LICENSE_URL = `${GITHUB_URL}/blob/main/LICENSE`;
export const SECURITY_POLICY_URL = `${GITHUB_URL}/blob/main/SECURITY.md`;
export const EXAMPLES_URL = `${GITHUB_URL}/tree/main/examples/broken-workloads`;
export const READONLY_ROLE_URL = `${GITHUB_URL}/blob/main/deploy/rbac/kubeiq-readonly.yaml`;

/**
 * Where "Join the Waitlist" leads. Today a GitHub issue form (.github/ISSUE_TEMPLATE/waitlist.yml);
 * swap this one value for a form when there is one. The app links to /pricing#waitlist.
 */
export const WAITLIST_URL = `${GITHUB_URL}/issues/new?template=waitlist.yml`;

/** The release this site describes, as a git tag: used to show how to pin a version. */
export const RELEASE_TAG = "v0.4.0";

/** The one install command. Every "Get Started" leads to /install, which shows this. */
export const INSTALL_COMMAND =
  "curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh";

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
];

export type NavLink = { href: string; label: string };

/** Pages besides the products, in the order the header and the phone menu show them. */
export const PAGES: NavLink[] = [
  { href: "/pricing", label: "Pricing" },
  { href: "/security", label: "Security" },
  { href: "/scorecard", label: "Scorecard" },
  { href: "/compare", label: "What It Does" },
  { href: "/install", label: "Install" },
];

/** Every page of the site, for the sitemap. */
export const ROUTES = ["/", ...PRODUCTS.map((p) => `/products/${p.slug}`), ...PAGES.map((p) => p.href)];

/** The one archival picture on the site: the chart under the product screenshots on the home page. */
export const PICTURE_CREDITS = [
  {
    title: "Admiralty Chart No 2613, Cape Levi to Fecamp",
    creator: "United Kingdom Hydrographic Office, 1894",
    page: "https://commons.wikimedia.org/wiki/File:Admiralty_Chart_No_2613_France_N._Coast_Sheet_XI_Cape_Levi_to_Fecamp,_Published_1894.jpg",
  },
];
