import type { Metadata } from "next";

import { ClusterCost } from "@/components/cost/cluster-cost";

export const metadata: Metadata = { title: "Cluster Cost · KubeiQ" };

export default function CostPage() {
  return <ClusterCost />;
}
