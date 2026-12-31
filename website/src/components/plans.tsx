import { Action, rise, TextLink } from "@/components/ui";
import { CHECKOUT_URL, FREE_LIMITS, PRO_PRICE } from "@/lib/site";

/** What the free core includes. Paid plans add room and organization features, never these. */
export const FREE_FEATURES = [
  "Cluster Doctor, Cluster Map, Cluster Manager, Cluster Security, Timeline and Pod Distribution",
  "Watch: scheduled scans and alerts",
  "The assistant, with any AI model or none",
  "The activity log, with search",
  "API tokens and an MCP server",
  "Sign in with Google, one company sign-in provider (OIDC) and two-factor sign-in",
  `As many users as you like, ${FREE_LIMITS.projects} project and ${FREE_LIMITS.clusters} clusters`,
];

/** Pro: one price for the whole installation, whatever the number of users or nodes. */
export const PRO_FEATURES = [
  "Everything in Free",
  "More projects and more clusters",
  "Custom roles",
  "Company sign-in with SAML and LDAP",
];

export const ENTERPRISE_FEATURES = [
  "Everything in Pro",
  "Activity export, retention and live stream",
  "An agreement and an invoice that fit your company",
];

/**
 * Where "buy Pro" leads. With a checkout address (set when the site is built) it is a real purchase;
 * without one a person issues the license, so the button says so and opens the contact form.
 */
export const PRO_ACTION = CHECKOUT_URL
  ? { href: CHECKOUT_URL, label: "Buy Pro" }
  : { href: "/contact?about=pro", label: "Ask for a License" };

const sentence = (items: string[]) => items.join(". ");
const name = "font-extrabold leading-[0.9] tracking-[-0.04em]";

/**
 * Pricing as colour fields meeting at hard edges. Free is the wide dark-on-light field, Pro is the
 * cyan one (the plan on sale), Enterprise and KubeiQ Cloud share the quiet column.
 */
export function Plans({ heading = true }: { heading?: boolean }) {
  return (
    <section data-reveal className="flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
      {heading && (
        <div className="frame grid gap-5 md:grid-cols-12">
          <h2 data-rise className="text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em] md:col-span-5">
            Pricing
          </h2>
          <p data-rise style={rise(1)} className="max-w-[48ch] text-lg leading-relaxed md:col-span-6 md:col-start-7">
            Every product is in the free, open source core, for as many users as you like. Pro is one
            flat price per installation for teams that need more room and their own roles
          </p>
        </div>
      )}
      <div className="grid lg:grid-cols-12">
        <div className="flex flex-col justify-between gap-12 bg-inverse p-6 text-inverse-ink sm:p-10 lg:col-span-5 lg:min-h-[min(88svh,820px)]">
          <div className="flex flex-col gap-5">
            <h3 data-rise className={`${name} text-[clamp(56px,5.5vw,96px)]`}>
              Free
            </h3>
            <p data-rise style={rise(1)} className="max-w-[28ch] text-xl font-semibold leading-snug">
              For anyone running Kubernetes, with every product included
            </p>
            <p data-rise style={rise(2)} className="max-w-[52ch] text-lg leading-relaxed text-inverse-ink/85">
              {sentence(FREE_FEATURES)}. Open source under Apache-2.0, on your own servers
            </p>
          </div>
          <div data-rise style={rise(3)} className="flex flex-col gap-6 sm:flex-row sm:items-end sm:justify-between lg:flex-col lg:items-start xl:flex-row xl:items-end">
            <p className="text-[clamp(96px,9vw,160px)] font-extrabold leading-[0.8] tracking-[-0.05em]">$0</p>
            <Action href="/install" className="w-full sm:w-auto">
              Get Started
            </Action>
          </div>
        </div>

        <div className="flex flex-col justify-between gap-12 bg-field p-6 text-field-ink sm:p-10 lg:col-span-4 lg:min-h-[min(88svh,820px)]">
          <div className="flex flex-col gap-5">
            <h3 data-rise className={`${name} text-[clamp(56px,5.5vw,96px)]`}>
              Pro
            </h3>
            <p data-rise style={rise(1)} className="max-w-[26ch] text-xl font-semibold leading-snug">
              For a team that has outgrown one project. One price, not per user and not per node
            </p>
            <p data-rise style={rise(2)} className="max-w-[44ch] text-lg font-medium leading-relaxed">
              {sentence(PRO_FEATURES)}. A license key switches it on in the installation you already run
            </p>
          </div>
          <div data-rise style={rise(3)} className="flex flex-col items-start gap-6">
            <p className="flex items-end gap-3">
              <span className="text-[clamp(96px,9vw,160px)] font-extrabold leading-[0.8] tracking-[-0.05em]">
                ${PRO_PRICE}
              </span>
              <span className="pb-1 text-lg font-bold leading-tight">
                a month,
                <br />
                per installation
              </span>
            </p>
            <Action href={PRO_ACTION.href} tone="ink" className="w-full sm:w-auto">
              {PRO_ACTION.label}
            </Action>
          </div>
        </div>

        <div className="grid sm:grid-cols-2 lg:col-span-3 lg:grid-cols-1">
          <div className="flex flex-col justify-between gap-10 bg-surface-2 p-6 sm:p-8">
            <div className="flex flex-col gap-4">
              <h3 data-rise className={`${name} text-[clamp(34px,2.8vw,48px)]`}>
                Enterprise
              </h3>
              <p data-rise style={rise(1)} className="max-w-[34ch] text-lg leading-relaxed">
                {sentence(ENTERPRISE_FEATURES)}. Priced per agreement
              </p>
            </div>
            <TextLink href="/contact?about=enterprise" className="text-lg font-bold decoration-current/40">
              Talk to Us
            </TextLink>
          </div>
          <div className="flex flex-col justify-between gap-10 bg-surface p-6 sm:p-8">
            <div className="flex flex-col gap-4">
              <h3 data-rise className={`${name} text-[clamp(34px,2.8vw,48px)]`}>
                KubeiQ Cloud
              </h3>
              <p data-rise style={rise(1)} className="max-w-[34ch] text-lg leading-relaxed">
                KubeiQ run for you, with your clusters connected through the agent. Not open yet
              </p>
            </div>
            <TextLink href="/cloud" className="text-lg font-bold decoration-current/40">
              Join the Waitlist
            </TextLink>
          </div>
        </div>
      </div>
    </section>
  );
}
