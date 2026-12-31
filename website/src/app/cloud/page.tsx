import { FeatureRows } from "@/components/blocks";
import { InstallBand } from "@/components/install-band";
import { LeadForm } from "@/components/lead-form";
import { PlainHero } from "@/components/plain-hero";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta({
  title: "KubeiQ Cloud Waitlist",
  description:
    "KubeiQ Cloud is KubeiQ run for you: your own instance, with your clusters connected through an agent that only connects out. It is not open yet. Join the waitlist.",
  path: "/cloud",
  share: "cloud",
});

/** Only what the hosted design already settles. No uptime, certificate or "we cannot see" promises. */
const PLAN = [
  {
    title: "Your Own KubeiQ",
    text: "Each customer gets a KubeiQ of their own, with its own database, its own encryption key and its own HTTPS address. It has the same products as the version you install yourself",
  },
  {
    title: "Clusters Connect Through the Agent",
    text: "On KubeiQ Cloud the agent is the only way to connect a cluster. It runs in the cluster and opens one outgoing connection, so the cluster opens no port. Its role is read-only with no access to Secrets. The agent is part of the version you install yourself, so you can read today exactly what it may do",
  },
  {
    title: "Your Model, Your Key",
    text: "AI works as it does when you host KubeiQ yourself: you add your own model and your own key, and you pay your provider. KubeiQ adds no charge for it",
  },
  {
    title: "What We Would Hold",
    text: "A hosted KubeiQ keeps what KubeiQ keeps: investigation results, settings and the activity log, on our servers. If that does not work for you, the self-hosted version stays free and open source",
  },
  {
    title: "What Is Not Decided",
    text: "The price, the region and the opening date. It starts as a private beta in which we set up each customer ourselves, and people on the waitlist hear first. We will not use your address for anything else",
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
