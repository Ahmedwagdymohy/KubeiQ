import type { ComponentType } from "react";

import { CostIcon, DistributionIcon, FleetIcon, ManagerIcon, MapIcon, ShieldIcon, StethoscopeIcon, TimelineIcon, UpgradeIcon } from "@/components/icons";
import type { ProductId } from "@/lib/api";

export const GITHUB_URL = "https://github.com/Ahmedwagdymohy/KubeiQ";

export type Page = {
  href: string;
  name: string;
  /** What the menu and the page call it, when that is shorter than the product's name. */
  label?: string;
  description: string;
  icon: ComponentType<{ width?: number; height?: number }>;
};

export type Product = Page & { id: ProductId };

/** Every product module (ADR 0006). Which of them this install runs: `useProducts`. */
export const PRODUCTS: Product[] = [
  {
    id: "doctor",
    href: "/doctor",
    name: "Cluster Doctor",
    description: "Find out why workloads fail and how to fix them",
    icon: StethoscopeIcon,
  },
  {
    id: "map",
    href: "/map",
    name: "Cluster Map",
    label: "Map",
    description: "See every resource, how it connects and what is unhealthy",
    icon: MapIcon,
  },
  {
    id: "manager",
    href: "/manager",
    name: "Cluster Manager",
    label: "Resources",
    description: "Browse every resource, read YAML, events and logs",
    icon: ManagerIcon,
  },
  {
    id: "security",
    href: "/security",
    name: "Cluster Security",
    label: "Security",
    description: "Misconfigurations, vulnerable images and compliance, with fixes",
    icon: ShieldIcon,
  },
  {
    id: "cost",
    href: "/cost",
    name: "Cluster Cost",
    label: "Cost",
    description: "What each cluster, namespace and workload costs, and where to spend less",
    icon: CostIcon,
  },
  {
    id: "upgrades",
    href: "/upgrades",
    name: "Upgrade Advisor",
    label: "Upgrades",
    description: "What the next Kubernetes version breaks, and what waiting costs",
    icon: UpgradeIcon,
  },
];

/** The product a page of the app belongs to, or null for the platform's own pages. */
export function productOf(href: string): ProductId | null {
  const [, first] = href.split(/[/?#]/);
  return PRODUCTS.find((p) => p.id === first)?.id ?? null;
}

/** Views across a cluster's resources, in the sidebar's Insights group. */
export const INSIGHTS: Page[] = [
  {
    href: "/timeline",
    name: "Timeline",
    description: "What happened in the cluster: events and KubeiQ's own activity",
    icon: TimelineIcon,
  },
  {
    href: "/distribution",
    name: "Pod Distribution",
    description: "How pods spread across nodes, and nodes you could remove",
    icon: DistributionIcon,
  },
  {
    href: "/fleet",
    name: "Fleet",
    description: "Search every cluster, list what each runs and compare two of them",
    icon: FleetIcon,
  },
];
