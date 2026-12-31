import { rise } from "@/components/ui";

const ABOARD = [
  {
    name: "Agent for Private Clusters",
    text: "New in 0.6. A small agent in the cluster connects out to KubeiQ, so the cluster opens no port and KubeiQ stores no credentials for it. Read-only, with no access to Secrets",
  },
  {
    name: "Apply Fix, With Undo",
    text: "For fixes KubeiQ knows exactly: review the change, apply it, check it, and undo it within 24 hours. Off until an admin turns cluster changes on",
  },
  {
    name: "MCP Server",
    text: "Claude Code, Cursor and other AI tools read KubeiQ's diagnosis, what changed and how it ended last time, inside your own access. They can never change anything",
  },
  {
    name: "Assistant",
    text: "Ask about the cluster in plain words: why is checkout failing, which pods restarted today. It checks the cluster live, read-only, inside the namespaces you may read. Needs an AI model",
  },
  {
    name: "Watch and Alerts",
    text: "Scans every cluster on a schedule, every 5 minutes unless you change it, and alerts in Slack, Microsoft Teams, Discord, Telegram, email or a webhook",
  },
  {
    name: "Timeline",
    text: "Kubernetes events and KubeiQ's own entries in one live feed, with repeated events grouped per workload",
  },
  {
    name: "Pod Distribution",
    text: "How evenly pods spread across nodes, pods per node against what each node can take, and the pods still waiting for a node",
  },
  {
    name: "Terminal and Logs",
    text: "In Cluster Manager: live logs with search, a shell in a container and its files. The shell and files need cluster changes turned on",
  },
  {
    name: "Command Palette",
    text: "Ctrl+K jumps to any page, resource kind or setting, and finds objects by name in the cluster you are on",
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
            The same install carries more than the four products. All of it is in the free core
          </p>
        </div>
        <ul className="grid gap-x-6 gap-y-12 sm:grid-cols-2 lg:grid-cols-3">
          {ABOARD.map((item, i) => (
            <li key={item.name} data-rise style={rise(i + 2)} className="flex flex-col gap-3">
              <h3 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">{item.name}</h3>
              <p className="max-w-[40ch] text-lg leading-relaxed">{item.text}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
