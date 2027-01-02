import { readFileSync } from "node:fs";
import path from "node:path";

/** One scenario of the public scoreboard and what the rules said about it, with no AI model. */
export type Scenario = { file: string; truth: string; found: boolean; line: string };
export type Tally = { found: number; total: number };
export type Scoreboard = {
  /** Written for the scoreboard, from what is broken. This is the score. */
  open: Tally;
  /** The workloads every release must pass. The rules were built against them: never add this to `open`. */
  gate: Tally;
  kubernetes: string;
  date: string;
  scenarios: Scenario[];
};

type Report = {
  columns: { column: string; kubernetes: string; date: string; sets: Record<"gate" | "scoreboard", { scenarios: number; found: number }> }[];
  scenarios: { file: string; set: string; truth: string; results: Record<string, { found: boolean; root_cause: string }> }[];
};

/**
 * The run in docs/scoreboard/scoreboard.json, read when the site is built, so no page can show a
 * number the scoreboard does not. `scenarios` is the open set, misses first.
 */
export function scoreboard(): Scoreboard {
  const file = path.join(process.cwd(), "..", "docs", "scoreboard", "scoreboard.json");
  const report = JSON.parse(readFileSync(file, "utf8")) as Report;
  const rules = report.columns.find((c) => c.column === "rules");
  if (!rules) throw new Error("docs/scoreboard/scoreboard.json has no run with rules only");
  const tally = (set: "gate" | "scoreboard"): Tally => ({ found: rules.sets[set].found, total: rules.sets[set].scenarios });
  return {
    open: tally("scoreboard"),
    gate: tally("gate"),
    kubernetes: rules.kubernetes,
    date: rules.date,
    scenarios: report.scenarios
      .filter((s) => s.set === "scoreboard")
      .map((s) => ({ file: s.file, truth: s.truth, found: s.results.rules.found, line: s.results.rules.root_cause }))
      .sort((a, b) => Number(a.found) - Number(b.found)),
  };
}
