import type { Metadata } from "next";
import { Suspense } from "react";

import { OAuthConsent } from "@/components/auth/oauth-consent";

export const metadata: Metadata = { title: "Connect an AI Tool · KubeiQ", robots: { index: false } };

export default function OAuthAuthorizePage() {
  return (
    <Suspense>
      <OAuthConsent />
    </Suspense>
  );
}
