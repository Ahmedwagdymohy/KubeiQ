import Link from "next/link";

import { Aboard } from "@/components/aboard";
import { BearingFinder } from "@/components/bearing-finder";
import { FeatureRows, Screen } from "@/components/blocks";
import { ChartTable } from "@/components/chart-table";
import { FailureBand } from "@/components/failure-band";
import { FieldHero } from "@/components/field-hero";
import { IncidentPlate } from "@/components/incident-plate";
import { InstallBand } from "@/components/install-band";
import { JsonLd } from "@/components/json-ld";
import { Plans } from "@/components/plans";
import { ScanStages } from "@/components/scan-stages";
import { scoreboard } from "@/lib/scoreboard";
import { GITHUB_URL, LICENSE_URL, RELEASE_TAG, SITE_DESCRIPTION, SITE_NAME, SITE_URL } from "@/lib/site";

const inline = "font-semibold underline decoration-2 underline-offset-4";

const WHY = [
  {
    title: "A Root Cause and a Fix With No Model",
    text: (
      <>
        Known failures are recognized by rules, so you get one line naming the cause and a complete fix
        command before any AI model is involved. The{" "}
        <Link href="/scorecard" className={inline}>
          scorecard
        </Link>{" "}
        shows every case we test, the ones it misses included
      </>
    ),
  },
  {
    title: "Proof Under Every Root Cause",
    text: "Show Evidence opens the exact log line, event or field behind a result. Connect Prometheus, your log store or Git and their evidence shows there too. When a model helped, you see what it looked at",
  },
  {
    title: "Watch Tells You Why",
    text: "Scheduled scans keep track of each failure. When a workload keeps failing, the alert carries the root cause, the fix command and since when, and a second message follows when it is resolved",
  },
  {
    title: "One Install, Read-Only",
    text: (
      <>
        One command installs every product on your own server, or in a cluster with Helm. KubeiQ only reads
        your clusters until an admin turns changes on, and never reads the values of Secrets. The{" "}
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
  operatingSystem: "Docker, Kubernetes",
  license: LICENSE_URL,
  sameAs: GITHUB_URL,
  image: `${SITE_URL}/screens/doctor-incident-dark.webp`,
  softwareVersion: RELEASE_TAG.replace(/^v/, ""),
  offers: { "@type": "Offer", price: "0", priceCurrency: "USD" },
};

/** Who publishes the site, with the one profile that exists: the repository. */
const ORGANIZATION = {
  "@context": "https://schema.org",
  "@type": "Organization",
  name: SITE_NAME,
  url: SITE_URL,
  logo: `${SITE_URL}/logo.png`,
  sameAs: [GITHUB_URL],
};

export default function Home() {
  const { open } = scoreboard();
  return (
    <>
      <JsonLd data={JSON_LD} />
      <JsonLd data={ORGANIZATION} />
      <FieldHero
        lines={["Know Why", "It Broke"]}
        shape="screen"
        sentence={
          <>
            KubeiQ finds why your Kubernetes workloads fail and hands you the commands to fix them.
            Self-hosted, read-only by default, and it works without an AI model
            <Link href="/scorecard" className={`mt-3 block text-base ${inline}`}>
              With no model it named the cause in {open.found} of {open.total} open test cases. See each one
            </Link>
          </>
        }
        figure={
          <Screen
            dark="/screens/home-hero-dark.webp"
            light="/screens/home-hero-light.webp"
            alt="Cluster Doctor on the demo cluster: payment is failing because the environment variable DATABASE_URL is missing, with the command that fixes it"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      />

      <FeatureRows
        title="Why KubeiQ"
        intro="Four things you can check for yourself after the install. Or start with a real scan, right below"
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
