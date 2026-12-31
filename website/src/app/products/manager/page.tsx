import { FeatureRows, Screen, Split } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { ProductLd } from "@/components/product-ld";
import { rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta({
  title: "Cluster Manager",
  description:
    "Browse every Kubernetes resource, custom resources included. Read and edit YAML with a diff, follow logs, open a terminal. Read-only by default.",
  path: "/products/manager",
  share: "manager",
});

const FEATURES = [
  {
    title: "Every Resource",
    text: "Workloads, networking, config, storage, access and your custom resources, found on the cluster itself. Cert-manager, KEDA, Karpenter, Gateway API and Argo Rollouts have views that say what matters",
  },
  {
    title: "Live Tables",
    text: "Lists follow the cluster as it changes. Pods show their real reason, restarts, CPU and memory against their limits. Sort, hide and reorder columns, and a failing row offers Investigate",
  },
  {
    title: "Edit YAML With a Diff",
    text: "Edit an object, review what the API server would store as a diff, then apply. A few seconds later KubeiQ checks whether something in the cluster set fields back, and says which",
  },
  {
    title: "Terminal and Files",
    text: "Open a shell in a container, browse its files and download one. Every session and download is recorded",
  },
  {
    title: "Helm Releases",
    text: "Status, revisions and the health of every object in a release, with the commands to get out of a failed or stuck one. Values are never read",
  },
  {
    title: "What Argo CD and Flux Deliver",
    text: "Every app with its sync state, its health and the revision in the cluster. An object's own page says which app delivered it",
  },
  {
    title: "Usage Over Time",
    text: "Connect a cluster's Prometheus, and pods and workloads get a history of CPU, memory, throttling and restarts, from an hour to 30 days",
  },
  {
    title: "Namespace Overview",
    text: "Workload health, usage against limits, quotas and recent warnings of one namespace on one page",
  },
  {
    title: "Safe by Default",
    text: "Read-only until an admin turns changes on. Secret values are never read, only names and metadata",
  },
  {
    title: "Changes You Can Trust",
    text: "Scale, restart, delete, cordon and drain, run or suspend a CronJob, each with a confirmation and limited to admins and project editors. Before you confirm, Blast Radius shows the Services, pods and volume claims it affects. A production cluster asks for its name first",
  },
];

/** Sample entries showing how Activity reads; each change and refusal gets one row. */
const ACTIVITY = [
  { time: "09:42", who: "maya", what: "Restarted", target: "checkout", ok: true },
  { time: "09:40", who: "omar", what: "Scaled to 3", target: "orders", ok: false },
  { time: "09:31", who: "maya", what: "Cordoned", target: "kind-worker", ok: true },
];

/** Fleet: the same questions, asked of every cluster (docs/user/fleet.md). */
const FLEET = [
  { title: "Inventory", text: "Kubernetes version, nodes, failing workloads and add-ons, one row per cluster. A row says when the clusters do not agree" },
  { title: "Search", text: "Type a name and see where it lives, in every cluster of your projects" },
  { title: "Compare", text: "Put a namespace from two clusters side by side and see what differs, for example before a release" },
];

export default function ManagerProductPage() {
  return (
    <>
      <ProductLd slug="manager" />
      <FieldHero
        lines={["Cluster", "Manager"]}
        size="title"
        shape="screen"
        sentence="Everything in your cluster in one place. Find any resource, read or edit its YAML, follow its logs, open a terminal, and jump to the map or an investigation"
        figure={
          <Screen
            dark="/screens/manager-dark.webp"
            light="/screens/manager-light.webp"
            alt="Cluster Manager listing deployments with one deployment open"
            priority
          />
        }
      />

      <FeatureRows
        title="The Whole Cluster, Read Safely"
        intro="One table per kind and a panel for the object you pick. Reading works from the first minute. Editing, the terminal and files need cluster changes turned on"
        rows={FEATURES}
      />

      <Split
        title="Logs That Keep Up"
        picture={<Screen dark="/screens/manager-logs-dark.webp" alt="Live logs of a pod in Cluster Manager" />}
      >
        <p>
          Follow a pod&apos;s logs live: new lines are added at the end and the view never reloads. Pause,
          search with next and previous, switch containers, or read the run before the last restart
        </p>
        <p>
          Errors and warnings are coloured, and you can copy or download what you see. With an AI model
          set, one click summarizes the log and points at the lines that matter
        </p>
      </Split>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
        <div className="frame flex flex-col gap-14 py-[clamp(56px,8vw,120px)]">
          <div className="grid gap-5 md:grid-cols-12">
            <h2 data-rise className="text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em] md:col-span-6">
              And Across All of Them
            </h2>
            <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
              Fleet, in the same sidebar, asks every cluster at once. It reads them when you ask, so the answer is
              as current as they are
            </p>
          </div>
          <ul className="grid gap-x-6 gap-y-10 md:grid-cols-3">
            {FLEET.map((view, i) => (
              <li key={view.title} data-rise style={rise(i + 2)} className="flex flex-col gap-3">
                <h3 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">{view.title}</h3>
                <p className="max-w-[40ch] text-lg leading-relaxed">{view.text}</p>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section data-reveal className="frame grid gap-10 pt-[clamp(96px,12vw,200px)] md:grid-cols-12 md:gap-6">
        <div className="flex flex-col gap-6 md:col-span-5">
          <h2 data-rise className="text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]">
            Every Change in the Log
          </h2>
          <p data-rise style={rise(1)} className="max-w-[44ch] text-lg leading-relaxed">
            A ship keeps a log of every course change. Cluster Manager does the same: every scale, restart,
            edit or delete, every terminal session, and every attempt that was refused, lands in Activity
            with who, what and when. Search it by action, user, cluster or text
          </p>
          <figure data-rise style={rise(2)} className="flex flex-col gap-3">
            <Screen dark="/screens/activity.webp" alt="Settings, Activity: sign-ins and every cluster change with who and when" />
            <figcaption className="text-base text-muted">Activity in Settings, from a demo install</figcaption>
          </figure>
        </div>
        <div className="flex flex-col gap-6 md:col-span-6 md:col-start-7">
          <div data-ui data-rise style={rise(2)} className="flex max-w-md flex-col gap-4 rounded-lg border border-border bg-bg p-6">
            <p className="font-semibold">Restart checkout?</p>
            <p className="text-sm text-muted">
              Kubernetes replaces its pods one by one, the same as kubectl rollout restart. This is recorded in
              the activity log.
            </p>
            <div className="flex justify-end gap-2">
              <span className="rounded-md border border-border px-4 py-2 text-sm font-medium">Cancel</span>
              <span className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-accent-ink">Restart</span>
            </div>
          </div>
          <div data-ui data-rise style={rise(3)} className="rounded-lg border border-border bg-bg">
            <p className="border-b border-border px-5 py-3 text-sm font-semibold">Activity</p>
            <table className="w-full text-left text-sm">
              <thead className="text-muted">
                <tr>
                  <th className="px-5 py-2 font-normal">Time</th>
                  <th className="px-2 py-2 font-normal">Who</th>
                  <th className="px-2 py-2 font-normal">What</th>
                  <th className="px-5 py-2 text-right font-normal">Result</th>
                </tr>
              </thead>
              <tbody>
                {ACTIVITY.map((a) => (
                  <tr key={a.time} className="border-t border-border">
                    <td className="px-5 py-2.5 tabular-nums text-muted">{a.time}</td>
                    <td className="px-2 py-2.5">{a.who}</td>
                    <td className="px-2 py-2.5">
                      {a.what} <code className="font-mono text-[13px]">{a.target}</code>
                    </td>
                    <td className={`px-5 py-2.5 text-right font-medium ${a.ok ? "" : "text-danger"}`}>
                      {a.ok ? "Done" : "Refused"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <InstallBand sentence="Install KubeiQ once and Cluster Manager is in the sidebar" />
    </>
  );
}
