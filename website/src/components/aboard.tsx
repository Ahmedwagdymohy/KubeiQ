import type { ReactNode } from "react";

import { Preview, rise } from "@/components/ui";

const ABOARD: { name: string; text: ReactNode; preview?: boolean }[] = [
  {
    name: "Apply Fix, With Undo",
    text: "For fixes KubeiQ knows exactly: review the change, apply it, see whether the problem is gone, and undo it within 24 hours. Off until an admin turns cluster changes on",
  },
  {
    name: "Automatic Fixes",
    preview: true,
    text: "Five kinds of fix KubeiQ may make alone, or after an editor says yes. Each is checked and put back if it did not help. Off by default, and never an AI model's idea",
  },
  {
    name: "Metrics, Logs and Git",
    text: "Connect Prometheus, a log store, or GitHub and GitLab, and a diagnosis can use what they know: throttled CPU, the line a deleted pod died on, the commit behind a rollout. Logs and Git are in Preview",
  },
  {
    name: "Watch and Alerts",
    text: "Scans every cluster on a schedule, every 5 minutes unless you change it, and alerts in Slack, Microsoft Teams, Discord, Telegram, email or a webhook",
  },
  {
    name: "Agent for Private Clusters",
    text: "A small agent in the cluster connects out to KubeiQ, so the cluster opens no port and KubeiQ stores no credentials for it. Read-only, with no access to Secrets",
  },
  {
    name: "MCP Server",
    text: "Claude Code, Cursor and other AI tools read KubeiQ's diagnosis inside your own access. They can propose a fix. Only a person can apply it",
  },
  {
    name: "Command Line",
    text: (
      <>
        <code className="font-mono text-base">kubeiq diagnose</code> answers in a terminal or a pipeline, and works as a
        kubectl plugin. Same cause, same fix, with a link to the app
      </>
    ),
  },
  {
    name: "Fleet",
    text: "Every cluster at once: which versions and add-ons run where, search by name, and how a namespace differs between staging and production",
  },
  {
    name: "Assistant",
    text: "Ask about the cluster in plain words: why is checkout failing, which pods restarted today. It checks live, read-only, inside the namespaces you may read. Needs an AI model",
  },
];

/** The rest of what one install carries, as a ledger of names on a quiet field. */
export function Aboard() {
  return (
    <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
      <div className="frame flex flex-col gap-14 py-[clamp(56px,8vw,120px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className="text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em] md:col-span-6">
            What Else Is Aboard
          </h2>
          <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            The same install carries more than the six products. All of it is in the free core
          </p>
        </div>
        <ul className="grid gap-x-6 gap-y-12 sm:grid-cols-2 lg:grid-cols-3">
          {ABOARD.map((item, i) => (
            <li key={item.name} data-rise style={rise(i + 2)} className="flex flex-col gap-3">
              <h3 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">
                {item.name}
                {item.preview && <Preview className="ml-3 align-middle" />}
              </h3>
              <p className="max-w-[40ch] text-lg leading-relaxed">{item.text}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
