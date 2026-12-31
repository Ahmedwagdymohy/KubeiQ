import { FeatureRows } from "@/components/blocks";
import { InstallBand } from "@/components/install-band";
import { LeadForm } from "@/components/lead-form";
import { PlainHero } from "@/components/plain-hero";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta({
  title: "KubeiQ Cloud Waitlist",
  description:
    "KubeiQ Cloud is KubeiQ run for you, with your clusters connected through an agent that only connects out. It is not open yet. Join the waitlist.",
  path: "/cloud",
  share: "cloud",
});

const PLAN = [
  {
    title: "The Same KubeiQ",
    text: "Cluster Doctor, Cluster Map, Cluster Manager and Cluster Security, as in the version you install yourself. The hosted one is not a different product with different features",
  },
  {
    title: "Your Clusters Connect Out",
    text: "A small agent in each cluster opens one outgoing connection. The cluster opens no port, and the agent's role is read-only with no access to Secrets. The agent is in KubeiQ today, so you can read exactly what it may do",
  },
  {
    title: "What We Would Hold",
    text: "A hosted KubeiQ keeps what KubeiQ keeps: investigation results, settings and the activity log, on our servers. If that does not work for you, the self-hosted version stays free and open source",
  },
  {
    title: "What Is Not Decided",
    text: "The price, the region and the opening date. It starts as a private beta, and people on the waitlist hear first. We will not use your address for anything else",
  },
];

export default function CloudPage() {
  return (
    <>
      <PlainHero
        lines={["KubeiQ", "Cloud"]}
        sentence="KubeiQ, run for you. It is not open yet. Leave your email and we will write when the private beta opens"
      >
        <LeadForm kind="cloud-waitlist" />
      </PlainHero>
      <FeatureRows title="What to Expect" intro="What is planned, and what is still open" rows={PLAN} />
      <InstallBand sentence="Until then: one command installs every product on your own servers" />
    </>
  );
}
