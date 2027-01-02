import { InstallBand } from "@/components/install-band";
import { LeadForm } from "@/components/lead-form";
import { PlainHero } from "@/components/plain-hero";
import { TextLink } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { GITHUB_URL, SECURITY_POLICY_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Contact",
  description: "Ask for a KubeiQ Pro license, talk about Enterprise, or ask a question before you install.",
  path: "/contact",
});

export default function ContactPage() {
  return (
    <>
      <PlainHero
        lines={["Talk", "to Us"]}
        sentence="Ask for a Pro license, talk about Enterprise, or ask anything before you install. A person reads every message"
      >
        <LeadForm kind="contact" />
      </PlainHero>
      <section data-reveal className="frame grid gap-10 pt-[clamp(72px,9vw,140px)] md:grid-cols-2 md:gap-6">
        <div data-rise className="flex flex-col items-start gap-3">
          <h2 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">Found a Bug?</h2>
          <p className="max-w-[44ch] text-lg leading-relaxed">
            Open an issue on GitHub. A wrong diagnosis counts as a bug: say what KubeiQ answered and what
            the cause really was
          </p>
          <TextLink href={`${GITHUB_URL}/issues`} className="text-lg font-bold decoration-current/40">
            Open an Issue
          </TextLink>
        </div>
        <div data-rise className="flex flex-col items-start gap-3">
          <h2 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">
            Found a Vulnerability?
          </h2>
          <p className="max-w-[44ch] text-lg leading-relaxed">
            Report it in private, never in a public issue. The security policy says how and what to
            expect
          </p>
          <TextLink href={SECURITY_POLICY_URL} className="text-lg font-bold decoration-current/40">
            Read the Security Policy
          </TextLink>
        </div>
      </section>
      <InstallBand />
    </>
  );
}
