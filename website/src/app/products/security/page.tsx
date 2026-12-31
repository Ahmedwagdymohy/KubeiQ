import { FeatureRows, Screen, Split } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { ProductLd } from "@/components/product-ld";
import { Preview, rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { guide } from "@/lib/site";

export const metadata = pageMeta({
  title: "Cluster Security",
  description:
    "Scan Kubernetes clusters with Trivy and Kubescape: misconfigurations, vulnerable images and NSA, MITRE and CIS compliance in one ranked list, and the fixes that close the most.",
  path: "/products/security",
  share: "security",
});

const FEATURES = [
  {
    title: "Two Scanners, One List",
    text: "Trivy checks images for known vulnerabilities and workloads for risky settings. Kubescape checks the cluster against NSA-CISA, MITRE ATT&CK and CIS. The same problem found by both shows once",
  },
  {
    title: "Ranked by Real Risk",
    text: "A workload behind a load balancer that runs as root comes before a theoretical issue in an internal job. Kubernetes' own objects stay out of the way until you ask",
  },
  {
    title: "Fix These First",
    text: "One newer image can close dozens of vulnerabilities, and one line in a chart can fix twelve objects. The fixes that close the most are at the top, worked out by rules",
  },
  {
    title: "Risks You Accept, Until a Date",
    text: "Some findings stay for a reason. Accept one with the reason and an end date, and it leaves the open list. It comes back by itself when the date passes or it gets worse",
  },
  {
    title: "Fixes You Review",
    text: "Fix with AI reads the live object and writes the patch and the complete kubectl command. Nothing is applied for you",
  },
  {
    title: "What Is New Since Last Time",
    text: "Scan every few hours, daily or weekly. Each scan shows what appeared and what was fixed, and sends one message about new critical findings",
  },
  {
    title: "Reports You Already Have",
    text: "If the cluster runs Trivy Operator, Kyverno or the Kubescape operator, KubeiQ reads their reports into the same list. It installs none of them",
  },
  {
    title: "Before It Reaches the Cluster",
    text: "Paste or upload Kubernetes YAML, a Helm chart or Terraform and get the same checks. Files are checked without a network and then deleted",
  },
  {
    title: "Scanners That Only Read",
    text: "KubeiQ puts a read-only window between the scanners and your cluster. Every write, every Secret and every exec is refused, and each scan shows what was refused",
  },
];

/** What is new and marked Preview in the app (docs/user/cluster-security.md). */
const PREVIEWS = [
  {
    title: "Supply Chain",
    text: "The images that run now, checked against the signers you trust. An SBOM on request, and OpenVEX statements for what does not affect you",
  },
  {
    title: "Policies",
    text: "What Kyverno, Gatekeeper and Kubernetes' own policies refuse or report, and who breaks them. KubeiQ drafts new ones as files. You apply them",
  },
  {
    title: "AI Workloads",
    text: "The agents, MCP servers and model servers in the cluster, and what each could reach if someone talked it into trying",
  },
  {
    title: "Loaded at Runtime",
    text: "With Kubescape's node agent in the cluster, the vulnerable packages a workload really loads come first",
  },
];

/** Requests one scan of a test cluster tried to make, as each scan reports them. */
const REFUSED = [
  { what: "Create an Event", count: 125 },
  { what: "List Secrets", count: 1 },
  { what: "Start a node Job", count: 0 },
];

export default function SecurityProductPage() {
  return (
    <>
      <ProductLd slug="security" />
      <FieldHero
        lines={["Cluster", "Security"]}
        size="title"
        shape="screen"
        sentence="Know how exposed your cluster is and what to fix first. Misconfigurations, vulnerable images and compliance in one list, with fixes you can run"
        figure={
          <Screen
            dark="/screens/security-dark.webp"
            light="/screens/security-light.webp"
            alt="Cluster Security overview with the score, findings by severity, framework scores and the fixes that close the most"
            priority
          />
        }
      />

      <FeatureRows
        title="Open-Source Scanners, Made Useful"
        intro="Trivy and Kubescape do the checking. KubeiQ merges, ranks and explains what they find"
        rows={FEATURES}
      />

      <Split
        title="Every Finding Explained"
        picture={<Screen dark="/screens/security-finding-dark.webp" alt="A finding open in Cluster Security with its fields to change and the checks that reported it" />}
      >
        <p>
          Open a finding to see why it ranks where it does, what it means, the exact fields to change and every check that
          reported it. Ask the assistant whether it matters in your cluster, or let AI write the fix
        </p>
      </Split>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
        <div className="frame flex flex-col gap-14 py-[clamp(56px,8vw,120px)]">
          <div className="grid gap-5 md:grid-cols-12">
            <div className="flex flex-col items-start gap-5 md:col-span-6">
              <h2 data-rise className="text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]">
                Beyond the Scan
              </h2>
              <Preview />
            </div>
            <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
              Four newer views, tried on test clusters only so far. All of them report, and none of them blocks a
              deployment.{" "}
              <a href={guide("cluster-security")} className="font-semibold underline decoration-2 underline-offset-4">
                Read the guide
              </a>
            </p>
          </div>
          <ul className="grid gap-x-6 gap-y-12 sm:grid-cols-2">
            {PREVIEWS.map((view, i) => (
              <li key={view.title} data-rise style={rise(i + 2)} className="flex flex-col gap-3">
                <h3 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">{view.title}</h3>
                <p className="max-w-[46ch] text-lg leading-relaxed">{view.text}</p>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section data-reveal className="frame grid gap-10 pt-[clamp(96px,12vw,200px)] md:grid-cols-12 md:gap-6">
        <div className="flex flex-col gap-6 md:col-span-5">
          <h2 data-rise className="text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]">
            Read-Only, Proven Every Scan
          </h2>
          <p data-rise style={rise(1)} className="max-w-[44ch] text-lg leading-relaxed">
            Scanners are written to be helpful, not careful. On our test cluster one tried to write events and list Secrets.
            KubeiQ refuses both before they reach the cluster, even with an admin kubeconfig, and tells you how often it did
          </p>
        </div>
        <div className="flex flex-col gap-6 md:col-span-6 md:col-start-7">
          <div data-ui data-rise style={rise(2)} className="rounded-lg border border-border bg-bg">
            <p className="border-b border-border px-5 py-3 text-sm font-semibold">Refused during one scan</p>
            <table className="w-full text-left text-sm">
              <tbody>
                {REFUSED.map((r) => (
                  <tr key={r.what} className="border-t border-border first:border-t-0">
                    <td className="px-5 py-2.5">{r.what}</td>
                    <td className="px-5 py-2.5 text-right tabular-nums text-muted">{r.count === 0 ? "Never tried: turned off" : r.count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <InstallBand sentence="Install KubeiQ once and Cluster Security is ready under the Products menu" />
    </>
  );
}
