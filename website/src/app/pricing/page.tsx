import Image from "next/image";
import type { ReactNode } from "react";

import { FeatureRows } from "@/components/blocks";
import { HelmWheel } from "@/components/helm-wheel";
import { InstallBand } from "@/components/install-band";
import { JsonLd } from "@/components/json-ld";
import { Plans, PRO_ACTION } from "@/components/plans";
import { DataTable, Mark } from "@/components/table";
import { Action, rise, TextLink } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { FREE_LIMITS, ON_SALE, PRO_LIMITS, PRO_PRICE, SITE_NAME, SITE_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Pricing",
  description: `KubeiQ's core is free and open source: every product, any number of users, ${FREE_LIMITS.projects} project and ${FREE_LIMITS.clusters} clusters. Pro is $${PRO_PRICE} a month for the whole installation.`,
  path: "/pricing",
  share: "pricing",
});

const yes = <Mark tone="yes" />;
const no = <Mark tone="no" />;

/** One row per thing a plan includes. Keep it in step with components/plans.tsx. */
const COMPARISON: { name: string; free: ReactNode; pro: ReactNode; enterprise: ReactNode }[] = [
  { name: "Cluster Doctor, Map, Manager and Security", free: yes, pro: yes, enterprise: yes },
  { name: "Cluster Cost and Upgrade Advisor (Preview)", free: yes, pro: yes, enterprise: yes },
  { name: "Root cause and fix command with no AI model", free: yes, pro: yes, enterprise: yes },
  { name: "The assistant and AI investigations, with your own model", free: yes, pro: yes, enterprise: yes },
  { name: "Watch: scheduled scans and alerts", free: yes, pro: yes, enterprise: yes },
  { name: "Metrics, runbooks, log stores and Git as evidence (the last two in Preview)", free: yes, pro: yes, enterprise: yes },
  { name: "Apply Fix with undo, and automatic fixes (Preview)", free: yes, pro: yes, enterprise: yes },
  { name: "Fleet: search and compare every cluster", free: yes, pro: yes, enterprise: yes },
  { name: "The KubeiQ Agent for private clusters", free: yes, pro: yes, enterprise: yes },
  { name: "Command line, API tokens and the MCP server", free: yes, pro: yes, enterprise: yes },
  { name: "Activity log, with search", free: yes, pro: yes, enterprise: yes },
  { name: "Sign in with Google and two-factor sign-in", free: yes, pro: yes, enterprise: yes },
  { name: "One company sign-in provider (OIDC)", free: yes, pro: yes, enterprise: yes },
  { name: "Projects with viewers and editors", free: yes, pro: yes, enterprise: yes },
  { name: "Users", free: "No limit", pro: "No limit", enterprise: "No limit" },
  { name: "Projects", free: String(FREE_LIMITS.projects), pro: "No limit", enterprise: "No limit" },
  { name: "Clusters", free: String(FREE_LIMITS.clusters), pro: String(PRO_LIMITS.clusters), enterprise: "No limit" },
  { name: "Custom roles", free: no, pro: yes, enterprise: yes },
  { name: "Company sign-in with SAML and LDAP", free: no, pro: yes, enterprise: yes },
  { name: "Groups at your identity provider decide roles", free: no, pro: yes, enterprise: yes },
  { name: "Support by email", free: no, pro: yes, enterprise: yes },
  { name: "Activity export, retention rules and a live activity stream", free: no, pro: no, enterprise: yes },
  { name: "Record of every AI tool call, with who made it", free: no, pro: no, enterprise: yes },
  { name: "Evidence packs: a mapping to NIS2, DORA and CRA requirements", free: no, pro: no, enterprise: yes },
  { name: "AI keys per team", free: no, pro: no, enterprise: <Mark tone="planned" /> },
  { name: "A contract and an invoice", free: no, pro: no, enterprise: yes },
  { name: "Price", free: "$0", pro: `$${PRO_PRICE} a month, per installation`, enterprise: "By agreement" },
];

const FAQ = [
  {
    title: "Is the Free Plan Limited in Features?",
    text: `No. Every product, Watch with its alerts, the assistant, the agent for private clusters and the activity log are in the free core, for any number of users. The limits are ${FREE_LIMITS.projects} project and ${FREE_LIMITS.clusters} clusters`,
  },
  {
    title: "What Does Per Installation Mean?",
    text: `One KubeiQ that you run is one installation. Pro is $${PRO_PRICE} a month for it, whether 4 people sign in or 40, and whatever the size of the clusters. There is no charge per user, per node or per investigation`,
  },
  {
    title: "How Do I Get Pro?",
    text: ON_SALE
      ? "Buy it on this page. You receive a license key, paste it in Settings, License, and the Pro features switch on in the installation you already run. Nothing is reinstalled or migrated"
      : "Pro and Enterprise are not on sale yet, and KubeiQ accepts no license key today. Ask for a license with the form and a person writes to you when they are. Until then the free core has every product",
  },
  {
    title: "Does an Evidence Pack Make Me Compliant?",
    text: "No. It sorts what KubeiQ recorded by the requirement it may help with: a mapping to evidence that your auditor still judges. It is no certificate, and it says where KubeiQ has nothing to show",
  },
  {
    title: "What Happens if I Stop Paying?",
    text: "Nothing is deleted and no cluster stops working. When a license ends, everything stays on for 14 days. After that the free limits apply to what you add, and the paid features can no longer be changed. What you already have keeps working",
  },
  {
    title: "Does KubeiQ Charge for AI?",
    text: "No. You connect your own model and pay your provider. KubeiQ adds nothing on top, shows the usage per day and can hold it to a daily budget. With a local model there is no provider bill at all",
  },
  {
    title: "Is It Open Source?",
    text: "The core is Apache-2.0: every product and everything on the Free plan. The Pro and Enterprise features live in a separate commercial part of the same repository, under their own license",
  },
  {
    title: "Does My Data Leave My Network?",
    text: "Only what you send to the AI model you choose, with passwords, tokens and keys masked first. With no model, or a local one, nothing leaves",
  },
];

/** What can be had today, for search engines: Pro is an offer only once it can be bought. */
const OFFERS = {
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  name: SITE_NAME,
  url: `${SITE_URL}/pricing`,
  applicationCategory: "DeveloperApplication",
  operatingSystem: "Docker, Kubernetes",
  offers: [
    { "@type": "Offer", name: "Free", price: "0", priceCurrency: "USD" },
    ...(ON_SALE
      ? [
          {
            "@type": "Offer",
            name: "Pro",
            price: String(PRO_PRICE),
            priceCurrency: "USD",
            description: "Per month, for one installation",
          },
        ]
      : []),
  ],
};

const FACTS = [
  {
    title: "One Install for Every Plan",
    text: "A license key switches paid features on in KubeiQ itself. No second product, and nothing to migrate",
    picture: "/screens/fact-install.webp",
    alt: "Settings, About: the version, database and encrypted secrets of this installation",
  },
  {
    title: "The Core Stays Open",
    text: "Paid plans add room and organization features: more projects and clusters, custom roles, SAML and LDAP. Never the tools themselves, and never a limit on users",
    picture: "/screens/overview-dark.webp",
    alt: "The KubeiQ Overview of a cluster with its failing workloads and why each one fails",
  },
  {
    title: "Your Servers, Your Model",
    text: "KubeiQ runs where you install it and talks to the AI model you choose, so the bill for tokens stays yours",
    picture: "/screens/fact-model.webp",
    alt: "Settings, AI Model: add a connection with its provider, model and key",
  },
];

const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";

export default function PricingPage() {
  return (
    <>
      <JsonLd data={OFFERS} />
      {/* A short poster, so the plans and their prices are in the first screen. */}
      <section data-reveal="now" className="relative overflow-hidden bg-field text-field-ink">
        <div aria-hidden className="pointer-events-none absolute -right-[30vw] -top-[20vw] aspect-square w-[80vw] md:-right-[6vw] md:-top-[22vw] md:w-[min(46vw,760px)]">
          <div data-turn="70" className="h-full w-full will-change-transform">
            <HelmWheel className="h-full w-full text-field-deep" cubeColor="var(--field)" />
          </div>
        </div>
        <div className="frame relative grid gap-4 pb-7 pt-7 md:grid-cols-12 md:items-end md:gap-6 md:pb-9 md:pt-10">
          <h1 data-rise className="shout text-[13vw] md:col-span-7 md:text-[clamp(56px,6.4vw,104px)]">
            Free to Steer
          </h1>
          <p data-rise style={rise(1)} className="max-w-[44ch] text-[17px] font-medium leading-snug md:col-span-5 md:text-lg">
            Every product is free and open source, for any number of users. Pro is ${PRO_PRICE} a month for
            the whole installation
          </p>
        </div>
      </section>

      <Plans heading={false} lead />

      <section data-reveal className="frame flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            What Each Plan Includes
          </h2>
          <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            Paid plans add room and organization features. The tools themselves are the same in every column.
            {!ON_SALE && " Pro and Enterprise are not on sale yet"}
          </p>
        </div>
        <div data-rise style={rise(2)}>
          <DataTable
            caption="What each plan includes"
            hint="Swipe the table sideways for Pro and Enterprise"
            minWidth={600}
            head={["", "Free", "Pro", "Enterprise"]}
            rows={COMPARISON.map((row) => ({ key: row.name, cells: [row.name, row.free, row.pro, row.enterprise] }))}
          />
        </div>
      </section>

      <FeatureRows
        title="Questions"
        intro="Short answers to what people ask before they install or buy"
        rows={FAQ}
      />

      <section id="pro" data-reveal className="mt-[clamp(96px,12vw,200px)] scroll-mt-8 bg-field text-field-ink">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className="text-[13vw] font-extrabold leading-[0.9] tracking-[-0.045em] md:col-span-6 md:text-[clamp(56px,6.5vw,112px)]">
            ${PRO_PRICE} a Month, Flat
          </h2>
          <div data-rise style={rise(1)} className="flex flex-col items-start gap-6 md:col-span-5 md:col-start-8 md:self-end">
            <p className="max-w-[44ch] text-lg font-medium leading-relaxed">
              Pro is for the team that needs a second project, more than {FREE_LIMITS.clusters} clusters (up
              to {PRO_LIMITS.clusters}), its own roles, or SAML or LDAP sign-in. The price stays the same when
              the team grows
            </p>
            <p className="max-w-[44ch] text-base leading-relaxed">
              {ON_SALE
                ? "You get a license key right after the purchase. Paste it in Settings, License"
                : "Not on sale yet. Ask with the form and a person writes to you when it is"}
            </p>
            <Action href={PRO_ACTION.href} tone="ink" className="w-full sm:w-auto">
              {PRO_ACTION.label}
            </Action>
            <TextLink href="/install" className="text-lg font-bold">
              Or install the free core first
            </TextLink>
          </div>
        </div>
      </section>

      {/* The app's "limit reached" message links to /pricing#waitlist: keep the anchor. */}
      <section id="waitlist" data-reveal className="frame grid scroll-mt-8 gap-6 pt-[clamp(96px,12vw,200px)] md:grid-cols-12">
        <h2 data-rise className={`${h2} md:col-span-6`}>
          KubeiQ Cloud Is Coming
        </h2>
        <div data-rise style={rise(1)} className="flex flex-col items-start gap-5 md:col-span-5 md:col-start-8 md:self-end">
          <p className="max-w-[46ch] text-lg leading-relaxed">
            The same KubeiQ, run for you. Your clusters connect out through the agent, so they open no
            port. It is not open yet and has no price yet
          </p>
          <Action href="/cloud" className="w-full sm:w-auto">
            Join the Waitlist
          </Action>
        </div>
      </section>

      <section data-reveal className="frame grid gap-10 pt-[clamp(96px,12vw,200px)] md:grid-cols-3 md:gap-6">
        {FACTS.map((f, i) => (
          <div key={f.title} data-rise style={rise(i)} className="flex flex-col gap-4">
            <div className="relative aspect-[4/3] overflow-hidden bg-surface">
              <Image src={f.picture} alt={f.alt} fill sizes="(min-width: 768px) 33vw, 100vw" className="object-contain p-4" />
            </div>
            <h2 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">{f.title}</h2>
            <p className="max-w-[38ch] text-lg leading-relaxed">{f.text}</p>
          </div>
        ))}
      </section>

      <InstallBand />
    </>
  );
}
