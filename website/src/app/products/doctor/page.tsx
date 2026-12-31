import Link from "next/link";

import { FeatureRows, Screen } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { Action, rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { EXAMPLE_COUNT, EXAMPLES_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Cluster Doctor",
  description:
    "Find out why Kubernetes workloads fail and how to fix them: a root cause, the proof behind it and a complete fix command, with or without an AI model.",
  path: "/products/doctor",
});

const inline = "font-semibold underline decoration-2 underline-offset-4";
const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";

/** Failures recognized with no AI model, by area. */
const RECOGNIZED = [
  {
    title: "Storage",
    text: "A volume claim that stays pending, a StorageClass that does not exist, a volume that fails to mount",
  },
  {
    title: "Quotas and Limits",
    text: "Pods refused by a ResourceQuota or a LimitRange",
  },
  {
    title: "Access",
    text: "A missing ServiceAccount, and Forbidden errors in an app's log, answered with the Role and RoleBinding that grant what it asked for",
  },
  {
    title: "Admission",
    text: "Admission webhooks that fail or deny, and Pod Security violations",
  },
  {
    title: "Jobs and Scaling",
    text: "A Job past its deadline, a CronJob that does not start, an autoscaler with a missing target, no metrics, or stuck at its maximum",
  },
  {
    title: "Network and Certificates",
    text: "An Ingress that points to a Service that is not there, CoreDNS down, cert-manager certificate expiry",
  },
  {
    title: "Nodes",
    text: "Evicted pods",
  },
];

/** From the cause to the end of the incident. */
const AFTER = [
  {
    title: "What Changed",
    text: "The rollout, ConfigMap edit, scaling or node change that came just before the failure, who made it when it went through KubeiQ, and the command to undo it",
  },
  {
    title: "Apply Fix",
    text: "For fixes the rules know exactly: see the change as the cluster would store it, apply it, watch whether the problem is gone, and undo it within 24 hours. Off until an admin turns cluster changes on",
  },
  {
    title: "Team Memory",
    text: "When a problem comes back, the diagnosis opens with how often it happened and what fixed it last time",
  },
  {
    title: "Alert Intake",
    text: "Alertmanager, PagerDuty and Opsgenie can send their alerts here. Each one starts an investigation of the workload it names",
  },
  {
    title: "Incident Reports",
    text: "Share what happened as a Slack message, a Markdown post-mortem, a PDF or a public link that expires. Links are off until an admin allows them",
  },
];

const SAFE = [
  {
    title: "Read-Only",
    text: "Cluster Doctor looks and explains. It changes something only when you review and apply a fix, after an admin has allowed changes. It never reads the values of Secrets",
  },
  {
    title: "Masked Before a Model",
    text: "Passwords, tokens and keys in logs and config are masked before anything reaches a model",
  },
  {
    title: "Your Model, or None",
    text: "OpenAI, Anthropic, OpenRouter, Bedrock, Azure, a LiteLLM proxy or a local model, with a daily token budget you set. Without one, known failures still get a root cause and a fix",
  },
];

/** A sample of the Evidence fold, written the way the app shows it for the payment example. */
const EVIDENCE = [
  {
    kind: "Log",
    title: "Log of container app (previous run), line 3",
    ref: "payment-6858dfbd56-bv8fn",
    text: "FATAL: required environment variable DATABASE_URL is not set",
  },
  {
    kind: "Event",
    title: "Event BackOff, 126 times",
    ref: "payment-6858dfbd56-bv8fn",
    text: "Back-off restarting failed container app in pod payment-6858dfbd56-bv8fn",
  },
];

export default function DoctorPage() {
  return (
    <>
      <FieldHero
        lines={["Cluster", "Doctor"]}
        size="title"
        shape="screen"
        sentence="Pick a cluster and a namespace. Cluster Doctor finds what is broken, names the root cause in one line and gives you the commands to fix it"
        figure={
          <Screen
            dark="/screens/doctor-incident-dark.webp"
            light="/screens/doctor-incident-light.webp"
            alt="Cluster Doctor showing a failing workload with its root cause and the fix command"
            priority
          />
        }
      />

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-inverse text-inverse-ink">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <p data-rise aria-hidden className="text-[44vw] font-extrabold leading-[0.74] tracking-[-0.065em] md:col-span-5 md:text-[clamp(160px,22vw,360px)]">
            {EXAMPLE_COUNT}
          </p>
          <div className="flex flex-col items-start gap-6 md:col-span-6 md:col-start-7 md:self-end">
            <h2 data-rise className={h2}>
              Tested on {EXAMPLE_COUNT} Broken Workloads Before Every Release
            </h2>
            <p data-rise style={rise(1)} className="max-w-[48ch] text-lg leading-relaxed">
              The repository holds {EXAMPLE_COUNT} workloads that are broken on purpose. Before a release,
              a test applies them to a real cluster and checks that Cluster Doctor names the right root
              cause for each and that its fix command works, with no AI model involved
            </p>
            <div data-rise style={rise(2)} className="flex w-full flex-col gap-5 sm:w-auto sm:flex-row sm:items-center">
              <Action href="/scorecard" tone="inverse" className="w-full sm:w-auto">
                See the Scorecard
              </Action>
              <a href={EXAMPLES_URL} className={`text-lg ${inline}`}>
                Read the workloads
              </a>
            </div>
          </div>
        </div>
      </section>

      <FeatureRows
        title="More Failures Known on Sight"
        intro="Beyond crash loops, image pulls, OOM kills, pending pods, probes and missing config. Each one gets a root cause and a fix command without a model"
        rows={RECOGNIZED}
      />

      <section data-reveal className="frame grid items-center gap-10 pt-[clamp(96px,12vw,200px)] md:grid-cols-12 md:gap-6">
        <div className="flex flex-col gap-5 md:col-span-5">
          <h2 data-rise className={h2}>
            Proof Under Every Root Cause
          </h2>
          <p data-rise style={rise(1)} className="max-w-[44ch] text-lg leading-relaxed">
            Show Evidence opens what the result rests on: the exact log line, the event or the field on the
            object. Each item links to that object in Cluster Manager, so you can read around it
          </p>
          <p data-rise style={rise(2)} className="max-w-[44ch] text-lg leading-relaxed">
            When an AI model took part, the fold also lists what it looked at. When there is little proof,
            Cluster Doctor says so
          </p>
        </div>
        <figure data-rise style={rise(2)} className="flex flex-col gap-3 md:col-span-6 md:col-start-7">
          <div data-ui className="rounded-lg border border-border bg-bg">
            <p className="flex items-center gap-2 px-4 py-2.5 text-sm font-semibold">
              Evidence <span className="font-normal text-subtle">2 items</span>
            </p>
            <ul className="flex flex-col gap-3 border-t border-border px-4 py-4">
              {EVIDENCE.map((item) => (
                <li key={item.kind} className="flex flex-col gap-1.5">
                  <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
                    <span className="text-xs font-semibold uppercase tracking-wide text-subtle">{item.kind}</span>
                    <span>{item.title}</span>
                    <span className="font-mono text-xs text-accent">{item.ref}</span>
                  </div>
                  <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-border bg-surface px-3 py-2 font-mono text-[13px] leading-relaxed">
                    {item.text}
                  </pre>
                </li>
              ))}
            </ul>
          </div>
          <figcaption className="text-base text-muted">A sample of how Evidence reads, for the payment example</figcaption>
        </figure>
      </section>

      <section data-reveal className="frame grid items-center gap-10 pt-[clamp(96px,12vw,200px)] md:grid-cols-12 md:gap-6">
        <figure data-rise style={rise(2)} className="flex flex-col gap-3 md:order-1 md:col-span-6">
          <div data-ui className="flex flex-col gap-3 rounded-lg border border-border bg-bg p-5">
            <p className="font-semibold leading-snug">
              Deployment payment in kubeiq-demo is failing on prod: CrashLoopBackOff
            </p>
            <p className="text-sm leading-relaxed text-muted">Environment variable DATABASE_URL is missing</p>
            <p className="break-all rounded-md bg-terminal px-3.5 py-2.5 font-mono text-[13px] leading-6 text-terminal-fg">
              Fix: kubectl set env deployment/payment DATABASE_URL=
              <span className="text-terminal-warn">&lt;database-url&gt;</span> -c app -n kubeiq-demo
            </p>
            <p className="text-sm leading-relaxed text-muted">Failing since 09:14 UTC. Third time in 7 days</p>
          </div>
          <div data-ui className="rounded-lg border border-border bg-bg p-5">
            <p className="font-semibold leading-snug">
              Resolved: Deployment payment in kubeiq-demo is failing on prod: CrashLoopBackOff
            </p>
          </div>
          <figcaption className="text-base text-muted">A sample alert and the message that follows it</figcaption>
        </figure>
        <div className="flex flex-col gap-5 md:order-2 md:col-span-5 md:col-start-8">
          <h2 data-rise className={h2}>
            Watch Keeps Scanning
          </h2>
          <p data-rise style={rise(1)} className="max-w-[44ch] text-lg leading-relaxed">
            Turn Watch on and KubeiQ scans your clusters on a schedule, every 5 minutes unless you change
            it. Each failure it finds is kept as an incident: open, resolved, or back again
          </p>
          <p data-rise style={rise(2)} className="max-w-[44ch] text-lg leading-relaxed">
            When a workload keeps failing, the alert carries the root cause, the fix command and since
            when. Overview shows the same under Needs Attention, with a list of what was resolved recently
          </p>
          <p data-rise style={rise(3)} className="max-w-[44ch] text-base leading-relaxed text-muted">
            Scheduled scans use rules only. Letting a model look at new incidents is a switch that is off
            by default, and it stays inside your daily token budget
          </p>
        </div>
      </section>

      <FeatureRows
        title="After the Cause"
        intro="Finding the reason is half of an incident. This is the other half"
        rows={AFTER}
      />

      <FeatureRows
        title="Safe to Point at Production"
        intro={
          <>
            Changes happen only when you run the commands yourself, or confirm them in KubeiQ once an
            admin allows it. The{" "}
            <Link href="/security" className={inline}>
              security page
            </Link>{" "}
            lists exactly what KubeiQ can read
          </>
        }
        rows={SAFE}
      />

      <InstallBand sentence="Install KubeiQ once and Cluster Doctor is in the sidebar" />
    </>
  );
}
