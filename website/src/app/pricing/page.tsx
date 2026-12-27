import Image from "next/image";
import type { ReactNode } from "react";

import { FeatureRows, Screen } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { Plans } from "@/components/plans";
import { DataTable, Mark } from "@/components/table";
import { Action, rise, TextLink } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { WAITLIST_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Pricing",
  description:
    "KubeiQ's core is free and open source with every product included. Pro and Enterprise are planned and not on sale yet.",
  path: "/pricing",
});

const yes = <Mark tone="yes" />;
const planned = <Mark tone="planned" />;
const no = <Mark tone="no" />;

/** One row per thing a plan includes. Free is what the code does today; the paid columns are planned. */
const COMPARISON: { name: string; free: ReactNode; pro: ReactNode; enterprise: ReactNode }[] = [
  { name: "Cluster Doctor, Cluster Map, Cluster Manager and Cluster Security", free: yes, pro: yes, enterprise: yes },
  { name: "Timeline and Pod Distribution", free: yes, pro: yes, enterprise: yes },
  { name: "Root cause and fix command with no AI model", free: yes, pro: yes, enterprise: yes },
  { name: "The assistant and AI investigations, with your own model", free: yes, pro: yes, enterprise: yes },
  { name: "Watch: scheduled scans and alerts", free: yes, pro: yes, enterprise: yes },
  { name: "Activity log, with search", free: yes, pro: yes, enterprise: yes },
  { name: "API tokens and the MCP server", free: yes, pro: yes, enterprise: yes },
  { name: "Sign in with Google and two-factor sign-in", free: yes, pro: yes, enterprise: yes },
  { name: "Projects with viewers and editors", free: yes, pro: yes, enterprise: yes },
  { name: "Users", free: "3", pro: "More", enterprise: "More" },
  { name: "Projects", free: "1", pro: "More", enterprise: "More" },
  { name: "Clusters", free: "3", pro: "More", enterprise: "More" },
  { name: "Custom roles", free: no, pro: planned, enterprise: planned },
  { name: "SSO with OIDC, LDAP and SAML", free: no, pro: no, enterprise: planned },
  { name: "Audit export and retention", free: no, pro: no, enterprise: planned },
  { name: "AI keys per team", free: no, pro: no, enterprise: planned },
  { name: "Managed hosting", free: no, pro: no, enterprise: planned },
];

const FAQ = [
  {
    title: "Is the Free Plan Limited in Features?",
    text: "No. Every product, Watch with its alerts, the assistant and the activity log are in the free core. The limits are 3 users, 1 project and 3 clusters",
  },
  {
    title: "Is It Open Source?",
    text: "The core is Apache-2.0: everything you install today. The paid features live in a separate commercial part of the same repository, under their own license",
  },
  {
    title: "Does My Data Leave My Network?",
    text: "Only what you send to the AI model you choose, with passwords, tokens and keys masked first. With no model, or a local one, nothing leaves",
  },
  {
    title: "When Are Paid Plans Coming?",
    text: "There is no date and there are no prices yet. Join the waitlist and say what you need",
  },
];

const FACTS = [
  {
    title: "One Install for Every Plan",
    text: "Paid features will be switched on with a license key in the same installation. Nothing to migrate",
    picture: "/screens/fact-install.jpg",
    alt: "Settings, About: the version, database and encrypted secrets of this installation",
  },
  {
    title: "The Core Stays Open",
    text: "Paid plans add room and organization features: more users, projects and clusters, roles, SSO. Never the tools themselves",
    picture: "/screens/fact-open.jpg",
    alt: "The KubeiQ Overview with the cluster ledger and the failing workloads",
  },
  {
    title: "Your Servers, Your Model",
    text: "KubeiQ runs where you install it and talks to the AI model you choose, so the bill for tokens stays yours",
    picture: "/screens/fact-model.jpg",
    alt: "Settings, AI Model: add a connection with its provider, model and key",
  },
];

const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";

export default function PricingPage() {
  return (
    <>
      <FieldHero
        lines={["Free to", "Steer"]}
        shape="screen"
        sentence="Every KubeiQ product is free and open source for 3 users, 1 project and 3 clusters. Pro and Enterprise are planned and not on sale yet"
        figure={
          <Screen
            dark="/screens/plan-seats.jpg"
            alt="Settings, Users: 2 of 3 users on the Free plan"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      />

      <Plans heading={false} />

      <section data-reveal className="frame flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            What Each Plan Includes
          </h2>
          <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            The Free column is what you install today. Pro and Enterprise are planned, so their columns
            can still change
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
        intro="Short answers to what people ask before they install"
        rows={FAQ}
      />

      <section id="waitlist" data-reveal className="mt-[clamp(96px,12vw,200px)] scroll-mt-8 bg-field text-field-ink">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className="text-[13vw] font-extrabold leading-[0.9] tracking-[-0.045em] md:col-span-6 md:text-[clamp(56px,6.5vw,112px)]">
            Join the Waitlist
          </h2>
          <div data-rise style={rise(1)} className="flex flex-col items-start gap-6 md:col-span-5 md:col-start-8 md:self-end">
            <p className="max-w-[44ch] text-lg font-medium leading-relaxed">
              Pro and Enterprise are not on sale yet. Tell us which plan you want and how many users and
              clusters you have, and we will let you know when it is ready
            </p>
            <p className="max-w-[44ch] text-base leading-relaxed">
              The waitlist is a form on GitHub, so you need a GitHub account and what you write is public.
              Leave out anything private
            </p>
            <Action href={WAITLIST_URL} tone="ink" className="w-full sm:w-auto">
              Join the Waitlist
            </Action>
            <TextLink href="/install" className="text-lg font-bold">
              Or install the free core now
            </TextLink>
          </div>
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
