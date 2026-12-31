import { FeatureRows, Screen, Split } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { ProductLd } from "@/components/product-ld";
import { Preview, rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { guide, VERIFIED_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Upgrade Advisor",
  description:
    "See what blocks the next Kubernetes version before you upgrade: removed API versions still in use, nodes too far behind and add-ons that do not support it.",
  path: "/products/upgrades",
  share: "upgrades",
});

const inline = "font-semibold underline decoration-2 underline-offset-4";
const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";

const CHECKS = [
  {
    title: "Old API Versions, and Who Writes Them",
    text: "An object written with a removed API version keeps running after the upgrade. The next helm upgrade or kubectl apply is what fails. KubeiQ lists each one with the version to move to and who wrote it: Helm, kubectl, Argo CD or an operator",
  },
  {
    title: "Old Calls Nobody Remembers",
    text: "The API server counts requests to deprecated APIs. With permission to read that count, KubeiQ shows the scripts and pipelines no manifest mentions",
  },
  {
    title: "Add-ons",
    text: "The versions of your autoscaler, kube-proxy, metrics-server, ingress controller, cert-manager and others. Where the project publishes a firm rule KubeiQ checks it, and where it does not KubeiQ says so",
  },
  {
    title: "Nodes Too Far Behind",
    text: "Nodes whose kubelet would fall outside the versions Kubernetes supports once the control plane moves",
  },
];

export default function UpgradesProductPage() {
  return (
    <>
      <ProductLd slug="upgrades" />
      <FieldHero
        lines={["Upgrade", "Advisor"]}
        size="title"
        shape="screen"
        sentence={
          <>
            Pick the next Kubernetes version and see what stands in the way, while there is still time to fix
            it. It only reads, and it needs no AI model
            <span className="mt-3 flex items-center gap-2.5 text-base">
              <Preview /> Tried on local clusters so far
            </span>
          </>
        }
        figure={
          <Screen
            dark="/screens/upgrades-dark.webp"
            light="/screens/upgrades-light.webp"
            alt="Upgrade Advisor for a test cluster: what blocks the next Kubernetes version, and what KubeiQ found for each add-on"
            priority
          />
        }
      />

      <FeatureRows
        title="What Breaks, Before It Does"
        intro="Four checks against the version you pick, up to three releases ahead"
        rows={CHECKS}
      />

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-inverse text-inverse-ink">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className="text-[13vw] font-extrabold leading-[0.9] tracking-[-0.045em] md:col-span-6 md:text-[clamp(56px,6.5vw,112px)]">
            Green Has to Be Earned
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[48ch] flex-col gap-4 text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            <p>
              A check that could not run is the one that surprises you on upgrade day. When KubeiQ may not read
              something, the report lists it under Not Checked with the reason
            </p>
            <p>The verdict stays short of green until that list is empty</p>
          </div>
        </div>
      </section>

      <Split
        title="What Each Add-on Needs"
        picture={
          <Screen
            dark="/screens/upgrades-addons-dark.webp"
            light="/screens/upgrades-addons-light.webp"
            alt="The add-ons of a test cluster in Upgrade Advisor, each with its version and whether it blocks the upgrade"
          />
        }
      >
        <p>
          Each add-on gets its version and one of four answers: it blocks the upgrade, it needs a look, it is
          for you to check, or it is fine
        </p>
        <p>
          On EKS, GKE and AKS the report also links to the provider&apos;s support calendar, because a version that
          leaves standard support can cost more
        </p>
      </Split>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className={`${h2} md:col-span-5`}>
            Know Its Limits
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[56ch] flex-col gap-4 text-lg leading-relaxed md:col-span-6 md:col-start-7">
            <p>
              The list of removed APIs follows the Kubernetes deprecation guide up to version 1.32. For newer
              versions, go by the calls the API server counts and the release notes. KubeiQ does not run the
              upgrade for you
            </p>
            <p>
              Upgrade Advisor is in Preview. Recognizing EKS, GKE and AKS is covered by tests and has not run
              on those services yet.{" "}
              <a href={VERIFIED_URL} className={inline}>
                See where KubeiQ has run
              </a>{" "}
              or{" "}
              <a href={guide("upgrade-advisor")} className={inline}>
                read the guide
              </a>
            </p>
          </div>
        </div>
      </section>

      <InstallBand sentence="Install KubeiQ once and Upgrade Advisor is in the sidebar, free on every plan" />
    </>
  );
}
