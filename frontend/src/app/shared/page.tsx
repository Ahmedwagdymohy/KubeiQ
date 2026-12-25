import type { Metadata } from "next";

import { SharedReport } from "@/components/doctor/shared-report";

/** Nothing about the report is in here: a chat app that previews the link gets this and no more. */
export const metadata: Metadata = {
  title: "Shared Report · KubeiQ",
  description: "A report somebody shared from KubeiQ",
  robots: { index: false, follow: false, noarchive: true },
  referrer: "no-referrer",
};

export default function SharedPage() {
  return <SharedReport />;
}
