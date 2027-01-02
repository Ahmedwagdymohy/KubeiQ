import type { Metadata } from "next";

import { UpgradeAdvisor } from "@/components/upgrade/upgrade-advisor";

export const metadata: Metadata = { title: "Upgrade Advisor · KubeiQ" };

export default function UpgradesPage() {
  return <UpgradeAdvisor />;
}
