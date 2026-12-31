import { Action, rise, TextLink } from "@/components/ui";
import { CHECKOUT_URL, FREE_LIMITS, ON_SALE, PRO_LIMITS, PRO_PRICE } from "@/lib/site";

/** What the free core includes. Paid plans add room and organization features, never these. */
export const FREE_FEATURES = [
  "All six products: Doctor, Map, Manager, Security, Cost and Upgrade Advisor",
  "Scheduled scans and alerts",
  "AI investigations and the assistant, with your own model. Known failures need none",
  "Metrics, log stores and Git as evidence",
  "The activity log, with search",
  "A command line, API tokens and an MCP server",
  "Sign in with Google, one company sign-in provider (OIDC) and two-factor sign-in",
  `As many users as you like, ${FREE_LIMITS.projects} project and ${FREE_LIMITS.clusters} clusters`,
];

/** Pro: one price for the whole installation, whatever the number of users or nodes. */
export const PRO_FEATURES = [
  "Everything in Free",
  `Any number of projects and up to ${PRO_LIMITS.clusters} clusters`,
  "Custom roles",
  "Company sign-in with SAML and LDAP",
  "Groups at your identity provider decide roles",
  "Support by email",
];

export const ENTERPRISE_FEATURES = [
  "Everything in Pro",
  "Any number of clusters",
  "Activity export, retention rules and a live activity stream",
  "A record of every AI tool call, and evidence sorted by NIS2, DORA and Cyber Resilience Act requirement",
  "A contract and an invoice",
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
 * cyan one, Enterprise and KubeiQ Cloud share the quiet column.
 *
 * Two arrangements of the same fields. On the home page each field is a tall poster with the price
 * at its foot. On the pricing page (`lead`) the name, the price and the button come first, so all
 * four plans can be read and acted on in the first screen, and what each includes follows.
 */
export function Plans({ heading = true, lead = false }: { heading?: boolean; lead?: boolean }) {
  const tall = lead ? "gap-8" : "justify-between gap-12 lg:min-h-[min(88svh,820px)]";
  const planName = lead ? "text-[clamp(44px,4.4vw,72px)]" : "text-[clamp(56px,5.5vw,96px)]";
  const price = lead ? "text-[clamp(72px,6.4vw,104px)]" : "text-[clamp(96px,9vw,160px)]";
  const Name = lead ? "h2" : "h3";

  const free = {
    name: (
      <Name data-rise className={`${name} ${planName}`}>
        Free
      </Name>
    ),
    about: (
      <>
        <p data-rise style={rise(1)} className="max-w-[28ch] text-xl font-semibold leading-snug">
          For anyone running Kubernetes, with every product included
        </p>
        <p data-rise style={rise(2)} className="max-w-[52ch] text-lg leading-relaxed text-inverse-ink/85">
          {sentence(FREE_FEATURES)}. Open source under Apache-2.0, on your own servers
        </p>
      </>
    ),
    buy: (
      <div
        data-rise
        style={rise(3)}
        className={`flex flex-col gap-6 ${lead ? "items-start" : "sm:flex-row sm:items-end sm:justify-between lg:flex-col lg:items-start xl:flex-row xl:items-end"}`}
      >
        <p className={`${price} font-extrabold leading-[0.8] tracking-[-0.05em]`}>$0</p>
        <Action href="/install" className="w-full sm:w-auto">
          Get Started
        </Action>
      </div>
    ),
  };
  const pro = {
    name: (
      <Name data-rise className={`${name} ${planName}`}>
        Pro
      </Name>
    ),
    about: (
      <>
        <p data-rise style={rise(1)} className="max-w-[26ch] text-xl font-semibold leading-snug">
          For a team that has outgrown one project. One price, not per user and not per node
        </p>
        <p data-rise style={rise(2)} className="max-w-[44ch] text-lg font-medium leading-relaxed">
          {sentence(PRO_FEATURES)}. {ON_SALE ? "A license key switches it on in the installation you already run" : "Not on sale yet: ask, and we write to you when it is"}
        </p>
      </>
    ),
    buy: (
      <div data-rise style={rise(3)} className="flex flex-col items-start gap-6">
        <p className="flex items-end gap-3">
          <span className={`${price} font-extrabold leading-[0.8] tracking-[-0.05em]`}>${PRO_PRICE}</span>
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
    ),
  };
  /** Poster: name and text on top, price at the foot. Lead: name, price and button, then the text. */
  const field = (plan: typeof free) =>
    lead ? (
      <>
        {plan.name}
        {plan.buy}
        <div className="flex flex-col gap-5">{plan.about}</div>
      </>
    ) : (
      <>
        <div className="flex flex-col gap-5">
          {plan.name}
          {plan.about}
        </div>
        {plan.buy}
      </>
    );
  const quietPlan = (title: string, status: string, text: string, link: { href: string; label: string }) => {
    const action = (
      <TextLink href={link.href} className="self-start text-lg font-bold decoration-current/40">
        {link.label}
      </TextLink>
    );
    return (
      <div className={`flex flex-col p-6 sm:p-8 ${lead ? "gap-5" : "justify-between gap-10"}`}>
        <div className="flex flex-col gap-4">
          <Name data-rise className={`${name} text-[clamp(34px,2.8vw,48px)]`}>
            {title}
          </Name>
          {lead && <p className="text-lg font-bold">{status}</p>}
          {lead && action}
          <p data-rise style={rise(1)} className="max-w-[34ch] text-lg leading-relaxed">
            {text}
            {lead ? "" : `. ${status}`}
          </p>
        </div>
        {!lead && action}
      </div>
    );
  };

  return (
    <section data-reveal={lead ? "now" : true} className={`flex flex-col gap-12 ${lead ? "" : "pt-[clamp(96px,12vw,200px)]"}`}>
      {heading && (
        <div className="frame grid gap-5 md:grid-cols-12">
          <h2 data-rise className="text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em] md:col-span-5">
            Pricing
          </h2>
          <p data-rise style={rise(1)} className="max-w-[48ch] text-lg leading-relaxed md:col-span-6 md:col-start-7">
            Every product is in the free, open source core, for as many users as you like. Pro is $
            {PRO_PRICE} a month per installation, with any number of projects, up to {PRO_LIMITS.clusters}{" "}
            clusters and your own roles
          </p>
        </div>
      )}
      <div className="grid lg:grid-cols-12">
        <div className={`flex flex-col bg-inverse p-6 text-inverse-ink sm:p-10 lg:col-span-5 ${tall}`}>{field(free)}</div>
        <div className={`flex flex-col bg-field p-6 text-field-ink sm:p-10 lg:col-span-4 ${tall}`}>{field(pro)}</div>
        <div className="grid sm:grid-cols-2 lg:col-span-3 lg:grid-cols-1">
          <div className="flex bg-surface-2">
            {quietPlan("Enterprise", lead ? "By agreement" : "Priced per agreement", sentence(ENTERPRISE_FEATURES), {
              href: "/contact?about=enterprise",
              label: "Talk to Us",
            })}
          </div>
          <div className="flex bg-surface">
            {quietPlan("KubeiQ Cloud", "Not open yet", "KubeiQ run for you, with your clusters connected through the agent", {
              href: "/cloud",
              label: "Join the Waitlist",
            })}
          </div>
        </div>
      </div>
    </section>
  );
}
