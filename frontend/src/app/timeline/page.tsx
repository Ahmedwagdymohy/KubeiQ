import type { Metadata } from "next";
import { Suspense } from "react";

import { Timeline } from "@/components/insights/timeline";

export const metadata: Metadata = { title: "Timeline · KubeiQ" };

export default function TimelinePage() {
  return (
    <Suspense>
      <Timeline />
    </Suspense>
  );
}
