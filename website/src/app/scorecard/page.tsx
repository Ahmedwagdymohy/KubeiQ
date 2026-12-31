import { Screen } from "@/components/blocks";
import { FieldHero } from "@/components/field-hero";
import { InstallBand } from "@/components/install-band";
import { DataTable, Mark } from "@/components/table";
import { rise } from "@/components/ui";
import data from "@/data/scorecard.json";
import { pageMeta } from "@/lib/meta";
import { scoreboard } from "@/lib/scoreboard";
import { EXAMPLE_COUNT, EXAMPLES_URL, GITHUB_URL, guide } from "@/lib/site";

const board = scoreboard();

export const metadata = pageMeta({
  title: "Scorecard",
  description: `How often KubeiQ names the cause of a broken workload with no AI model: ${board.open.found} of ${board.open.total} open test cases, every miss included, and the test each release must pass.`,
  path: "/scorecard",
});

/** One broken workload from examples/broken-workloads and what the release test saw. */
type Scenario = {
  file: string;
  failure: string;
  workload: string;
  root_cause: string;
  command: string;
  found: boolean;
  /** true: the workload recovered. "runs": the command ran, the example cannot recover. */
  fixed: boolean | "runs";
};

/** src/data/scorecard.json, filled from the release test's report. Empty until a run is published. */
type Scorecard = {
  generated: string | null;
  kubernetes: string | null;
  settle_seconds: number | null;
  scenarios: Scenario[];
};

const scorecard = data as Scorecard;

const inline = "font-semibold underline decoration-2 underline-offset-4";
const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";
const TEST_URL = `${GITHUB_URL}/blob/main/backend/tests/e2e/test_examples.py`;
const EXPECTED_URL = `${GITHUB_URL}/blob/main/examples/broken-workloads/expected.yaml`;

function Fixed({ fixed }: { fixed: Scenario["fixed"] }) {
  if (fixed === "runs") return <Mark tone="planned">Runs</Mark>;
  return <Mark tone={fixed ? "yes" : "no"} />;
}

export default function ScorecardPage() {
  const { scenarios, generated, kubernetes, settle_seconds } = scorecard;
  const published = scenarios.length > 0;
  const found = scenarios.filter((s) => s.found).length;
  const recovered = scenarios.filter((s) => s.fixed === true).length;
  const ran = scenarios.filter((s) => s.fixed === "runs").length;

  return (
    <>
      <FieldHero
        lines={["Score", "Card"]}
        shape="screen"
        sentence="Workloads broken on purpose, a real cluster, no AI model. What KubeiQ found, what it missed, and how to run it yourself"
        figure={
          <Screen
            dark="/screens/stage-cause.webp"
            alt="Cluster Doctor naming the root cause of payment: environment variable DATABASE_URL is missing"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      />

      <section data-reveal className="frame flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            {board.open.found} of {board.open.total} on the Open Set
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[48ch] flex-col gap-4 text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            <p>
              This is the score. Each case was written from what is broken and asks for the thing itself, such
              as the missing file&apos;s name. Naming only the symptom counts as a miss. The misses come first
            </p>
            <p className="text-base text-muted">
              Rules only, run on {board.date}, Kubernetes {board.kubernetes}. No result with an AI model has been
              published yet.{" "}
              <a href={guide("scoreboard")} className={`${inline} text-ink`}>
                Run it yourself
              </a>
            </p>
          </div>
        </div>
        {/* A phone has no room for three columns: each case becomes its own short block. */}
        <dl data-rise style={rise(2)} className="flex flex-col sm:hidden">
          {board.scenarios.map((s, i) => (
            <div key={s.file} className={`bleed flex flex-col gap-2 py-5 ${i % 2 === 0 ? "bg-surface" : ""}`}>
              <dt className="text-lg font-bold leading-snug">{s.truth}</dt>
              <dd className="flex flex-col gap-1.5 text-base">
                <Mark tone={s.found ? "yes" : "no"}>{s.found ? "Cause found" : "Missed"}</Mark>
                <span className="text-muted [overflow-wrap:anywhere]">{s.line}</span>
              </dd>
            </div>
          ))}
        </dl>
        <div data-rise style={rise(2)} className="hidden sm:block">
          <DataTable
            caption="The open set, case by case"
            head={["What Is Broken", "Cause Found", "What KubeiQ Said"]}
            minWidth={860}
            rows={board.scenarios.map((s) => ({
              key: s.file,
              cells: [
                <span key="t" className="block max-w-[44ch] font-semibold">
                  {s.truth}
                </span>,
                <Mark key="m" tone={s.found ? "yes" : "no"} />,
                <span key="l" className="block max-w-[48ch] text-base text-muted [overflow-wrap:anywhere]">
                  {s.line}
                </span>,
              ],
            }))}
          />
        </div>
      </section>

      <section data-reveal className="frame flex flex-col gap-12 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            {published ? `${found} of ${scenarios.length} on the Release Gate` : "Release Gate Not Published Yet"}
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[48ch] flex-col gap-4 text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            {published ? (
              <>
                <p>
                  A separate test. KubeiQ&apos;s rules were built against these {scenarios.length} workloads, so a
                  release has to pass all of them before it ships. It guards against going backwards and is not a
                  measure of quality
                </p>
                <p>
                  Here the fix is run too. The command brought {recovered} of {scenarios.length} workloads back to healthy.
                  {ran > 0 && ` For ${ran} more it ran without an error, on an example that cannot recover by design.`}
                </p>
                <p className="text-base text-muted">
                  {[
                    generated && `Run on ${generated}`,
                    kubernetes && `Kubernetes ${kubernetes}`,
                    settle_seconds !== null && `every failure found within ${settle_seconds} seconds of applying the workloads`,
                  ]
                    .filter(Boolean)
                    .join(", ")}
                </p>
              </>
            ) : (
              <p>
                The table for this release has not been published yet. The test that produces it already
                runs before every release, and you can run it yourself from the repository
              </p>
            )}
          </div>
        </div>

        {published && (
          <div data-rise style={rise(2)}>
            <DataTable
              caption="Result per broken workload"
              hint="Swipe the table sideways for the fix commands"
              head={["Scenario", "Root Cause Found With No Model", "Fix Command Worked"]}
              minWidth={860}
              rows={scenarios.map((s) => ({
                key: s.file,
                cells: [
                  <span key="s" className="flex flex-col gap-1">
                    <span>{s.failure}</span>
                    <code className="break-all font-mono text-[13px] font-normal leading-6 text-muted">{s.workload}</code>
                  </span>,
                  <span key="r" className="flex flex-col gap-1.5">
                    <Mark tone={s.found ? "yes" : "no"} />
                    <span className="text-base text-muted">{s.root_cause}</span>
                  </span>,
                  <span key="f" className="flex flex-col gap-1.5">
                    <Fixed fixed={s.fixed} />
                    <code className="break-all font-mono text-[13px] leading-6 text-muted">{s.command}</code>
                  </span>,
                ],
              }))}
            />
          </div>
        )}
      </section>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className={`${h2} md:col-span-5`}>
            How the Gate Is Run
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[56ch] flex-col gap-4 text-lg leading-relaxed md:col-span-6 md:col-start-7">
            <p>
              A{" "}
              <a href={TEST_URL} className={inline}>
                test
              </a>{" "}
              applies the{" "}
              <a href={EXAMPLES_URL} className={inline}>
                {EXAMPLE_COUNT} broken workloads
              </a>{" "}
              to a local kind cluster and scans the namespace with no AI model set. For each workload it
              compares the root cause with the one written down in{" "}
              <a href={EXPECTED_URL} className={inline}>
                expected.yaml
              </a>
              , then runs the suggested fix command as shown and waits for the workload to become healthy
            </p>
            <p>
              Runs means the command ran without an error on an example that cannot recover, such as a
              Job that has already failed. A placeholder KubeiQ cannot know, like a database address, is
              filled with a test value first
            </p>
            <p>
              The open set above has its own runner and its own expected causes. The two results are never
              added together
            </p>
          </div>
        </div>
      </section>

      <InstallBand sentence="Apply the same broken workloads to a test cluster and check the result yourself" />
    </>
  );
}
