import { FeatureRows, Screen, Split } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { ProductLd } from "@/components/product-ld";
import { DataTable } from "@/components/table";
import { Preview, rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import { guide } from "@/lib/site";

export const metadata = pageMeta({
  title: "Cluster Cost",
  description:
    "What a Kubernetes cluster costs a month, by namespace and workload, with idle cost, savings and right-sizing. Self-hosted, free and with nothing to install in the cluster.",
  path: "/products/cost",
  share: "cost",
});

const inline = "font-semibold underline decoration-2 underline-offset-4";
const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";

/** The words Cluster Cost puts beside every amount (docs/user/cluster-cost.md). */
const PRICES = [
  { name: "List price", text: "The public on-demand price of the node's instance type in its region, for AWS, Azure and Google Cloud" },
  { name: "Your prices", text: "A price sheet you fill in: a rate per core and GB, prices per instance type, your discount, your currency" },
  { name: "OpenCost", text: "Node and disk prices from an OpenCost already in the cluster, once an admin confirms which one" },
  { name: "Generic rate", text: "KubeiQ does not know what the node costs, so it used the rates on the Prices page" },
];

/** The nine checks behind Savings. */
const SAVINGS = [
  "Idle workloads",
  "Abandoned namespaces",
  "Requests far above use",
  "Workloads that never became ready",
  "Empty nodes",
  "Volumes nothing claims",
  "Volume claims no pod mounts",
  "Load balancers with nothing behind them",
  "Workloads left at zero",
];

/** How a recommendation is applied, in order. */
const APPLY = [
  { title: "Measured for a Day First", text: "KubeiQ applies a recommendation only after 24 hours of its own measurements, so a daily peak is in it" },
  { title: "Reviewed by You", text: "You see the fields that change, after the cluster has tried them without saving" },
  { title: "Watched for an Hour", text: "Or as long as you choose, from 30 minutes up. KubeiQ follows the new pods" },
  { title: "Put Back if It Hurts", text: "The old values return if the new pods run out of memory, keep restarting or fit on no node" },
];

const MORE = [
  {
    title: "Budgets and Alerts",
    text: "A budget for a cluster or a namespace, with where the month will end. Messages for a budget nearly used, for a day that costs clearly more than last week, and a weekly digest",
  },
  {
    title: "Sleep Outside Working Hours",
    text: "A development namespace scales to zero at night and comes back in the morning, with Wake Now for the late shift. Not available on a cluster labelled production",
  },
  {
    title: "Why Nodes Are Not Removed",
    text: "One strict disruption budget can hold a node in place for months. KubeiQ names what holds each node and what to do about it, and leaves your autoscaler alone",
  },
  {
    title: "Who Holds the GPUs",
    text: "Which workloads were given a GPU, what that costs, what is waiting for one, and what was given to nobody",
  },
  {
    title: "Every Cluster in One Total",
    text: "The run-rate of each cluster you can see, side by side, in the currency of your price sheet",
  },
];

export default function CostProductPage() {
  return (
    <>
      <ProductLd slug="cost" />
      <FieldHero
        lines={["Cluster", "Cost"]}
        size="title"
        shape="screen"
        sentence={
          <>
            What a cluster costs a month, who is charged for it and how much sits idle. Nothing to
            install in the cluster and no bill to connect
            <span className="mt-3 flex items-center gap-2.5 text-base">
              <Preview /> New, with little time on real clusters so far
            </span>
          </>
        }
        figure={
          <Screen
            dark="/screens/cost-dark.webp"
            light="/screens/cost-light.webp"
            alt="Cluster Cost for a test cluster: the cost of a month, how much is idle, where it goes and which namespace is charged"
            priority
          />
        }
      />

      <section data-reveal className="frame flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            Every Amount Says Where It Comes From
          </h2>
          <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            These are estimates of what runs now, not your cloud bill. Each row names the price behind it, so
            you know which numbers to trust and which to replace with your own
          </p>
        </div>
        <div data-rise style={rise(2)}>
          <DataTable
            caption="Where a price in Cluster Cost comes from"
            head={["Marked As", "What the Price Is"]}
            minWidth={320}
            rows={PRICES.map((p) => ({ key: p.name, cells: [p.name, <span key="t" className="text-muted">{p.text}</span>] }))}
          />
        </div>
      </section>

      <Split
        title="Nine Ways Clusters Waste Money"
        picture={
          <Screen
            dark="/screens/cost-savings-dark.webp"
            light="/screens/cost-savings-light.webp"
            alt="Savings in Cluster Cost: what could be saved a month and the workloads that reserve much more than they use"
          />
        }
      >
        <p>
          Savings lists what costs money and does nothing, the most money first. Each finding shows what KubeiQ
          saw and how sure it is, and counts nothing twice
        </p>
        <ul className="flex flex-col gap-1.5 text-base font-semibold">
          {SAVINGS.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ul>
      </Split>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-inverse text-inverse-ink">
        <div className="frame flex flex-col gap-14 py-[clamp(56px,8vw,120px)]">
          <div className="grid gap-5 md:grid-cols-12">
            <h2 data-rise className={`${h2} md:col-span-6`}>
              Right-Sizing With a Way Back
            </h2>
            <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
              KubeiQ works out the request each container should have from what it used. Run the command
              yourself, or let KubeiQ apply it. Off until an admin turns cluster changes on
            </p>
          </div>
          <ol className="grid gap-x-6 gap-y-10 sm:grid-cols-2 lg:grid-cols-4">
            {APPLY.map((step, i) => (
              <li key={step.title} data-rise style={rise(i + 2)} className="flex flex-col gap-3">
                <h3 className="text-[clamp(24px,2vw,32px)] font-extrabold leading-[1.05] tracking-[-0.03em]">{step.title}</h3>
                <p className="max-w-[34ch] text-lg leading-relaxed">{step.text}</p>
              </li>
            ))}
          </ol>
          <p data-rise className="max-w-[64ch] text-lg leading-relaxed">
            A ledger keeps every change with who made it and what it has saved so far. It counts only the
            hours KubeiQ saw the new values in place, so the total is the least that was saved
          </p>
        </div>
      </section>

      <FeatureRows
        title="Keep It From Growing Back"
        intro="Once you know where the money goes, these keep it there"
        rows={MORE}
      />

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className={`${h2} md:col-span-5`}>
            What It Cannot Tell You
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[56ch] flex-col gap-4 text-lg leading-relaxed md:col-span-6 md:col-start-7">
            <p>
              Committed-use discounts, savings plans, network traffic and support are not in the numbers. Your
              own discount is, once you enter it. Lower requests free room on nodes, and the bill falls when a
              node goes away
            </p>
            <p>
              Cluster Cost is in Preview. It has run on test clusters, and never next to a real cloud bill or a
              real OpenCost. Try sleep schedules and applied changes on a cluster that is not
              production first
            </p>
            <p>
              <a href={guide("cluster-cost")} className={inline}>
                Read how each number is made
              </a>
            </p>
          </div>
        </div>
      </section>

      <InstallBand sentence="Install KubeiQ once and Cluster Cost is in the sidebar, free on every plan" />
    </>
  );
}
