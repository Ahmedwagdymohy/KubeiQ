import Link from "next/link";

import { Aboard } from "@/components/aboard";
import { BearingFinder } from "@/components/bearing-finder";
import { FeatureRows, Screen } from "@/components/blocks";
import { ChartTable } from "@/components/chart-table";
import { FailureBand } from "@/components/failure-band";
import { FieldHero } from "@/components/field-hero";
import { IncidentPlate } from "@/components/incident-plate";
import { InstallBand } from "@/components/install-band";
import { Plans } from "@/components/plans";
import { ScanStages } from "@/components/scan-stages";
import { TextLink } from "@/components/ui";
import { EXAMPLE_COUNT, GITHUB_URL, LICENSE_URL, SITE_DESCRIPTION, SITE_NAME, SITE_URL } from "@/lib/site";

const inline = "font-semibold underline decoration-2 underline-offset-4";

const WHY = [
  {
    title: "A Root Cause and a Fix With No Model",
    text: (
      <>
        Known failures are recognized by rules, so you get one line naming the cause and a complete fix
        command before any AI model is involved. Every release is tested on {EXAMPLE_COUNT} broken
        workloads, and the{" "}
        <Link href="/scorecard" className={inline}>
          scorecard
        </Link>{" "}
        shows the result
      </>
    ),
  },
  {
    title: "Proof Under Every Root Cause",
    text: "Show Evidence opens the exact log line, event or field behind a result, each linked to the object in Cluster Manager. When a model helped, you see what it looked at",
  },
  {
    title: "Watch Tells You Why",
    text: "Scheduled scans keep track of each failure. When a workload keeps failing, the alert carries the root cause, the fix command and since when, and a second message follows when it is resolved",
  },
  {
    title: "One Install, Read-Only",
    text: (
      <>
        One command installs every product on your own servers. KubeiQ only reads your clusters until an
        admin turns changes on, and never reads the values of Secrets. The{" "}
        <Link href="/security" className={inline}>
          security page
        </Link>{" "}
        has the details
      </>
    ),
  },
];

/** Structured data for search engines: what KubeiQ is, that it is free, and where the code lives. */
const JSON_LD = {
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  name: SITE_NAME,
  description: SITE_DESCRIPTION,
  url: SITE_URL,
  applicationCategory: "DeveloperApplication",
  operatingSystem: "Docker",
  license: LICENSE_URL,
  sameAs: GITHUB_URL,
  image: `${SITE_URL}/screens/doctor-incident-dark.jpg`,
  offers: { "@type": "Offer", price: "0", priceCurrency: "USD" },
};

export default function Home() {
  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(JSON_LD).replace(/</g, "\\u003c") }}
      />
      <FieldHero
        lines={["Know Why", "It Broke"]}
        shape="screen"
        sentence="KubeiQ finds why your Kubernetes workloads fail and hands you the commands to fix them. Self-hosted, read-only by default, and it works without an AI model"
        figure={
          <Screen
            dark="/screens/hero-overview-dark.jpg"
            light="/screens/hero-overview-light.jpg"
            alt="KubeiQ Overview: 9 failing of 25 workloads, with workload health for every namespace"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      >
        <TextLink href="#bearing" className="relative text-lg font-bold">
          See a Real Scan
        </TextLink>
      </FieldHero>

      <FeatureRows
        title="Why KubeiQ"
        intro="Four things you can check for yourself after the install"
        rows={WHY}
      />

      <section id="bearing" data-reveal className="frame scroll-mt-8 pt-[clamp(96px,12vw,200px)]">
        <BearingFinder />
      </section>

      <section data-reveal className="frame pt-[clamp(96px,12vw,200px)]">
        <ScanStages />
      </section>

      <section data-reveal className="frame pt-[clamp(96px,12vw,200px)]">
        <IncidentPlate />
      </section>

      <ChartTable />

      <Aboard />

      <FailureBand />

      <Plans />

      <InstallBand />
    </>
  );
}
