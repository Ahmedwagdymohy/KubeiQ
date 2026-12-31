# 0041 — A public scoreboard: numbers come from runs, graded by fixed patterns

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0005 (rules first, then a model), 0016 (the 18-scenario release gate)

## Context
"AI finds your root cause" is a claim every tool in this market makes and nobody shows. KubeiQ has a
release gate of 18 broken workloads, which proves the rules on those 18 and is not published as a
number anyone can check. Buyers ask two things: how often is it right, and how much of that needs a
paid model.

## Decision
1. **A larger, public set.** `examples/scoreboard/` adds 38 single-fault scenarios to the 18 of the
   gate: 56 in all, across configuration, images, scheduling, probes, crashes, storage, admission,
   networking, autoscaling and jobs. Each is a plain manifest in its own `kubeiq-eval*` namespace.
2. **One runner, one column per run.** `python -m tests.e2e.scoreboard run` scans a local cluster
   and writes one result file: rules only, or rules plus one model (hosted or local, by its
   LiteLLM name). `build` turns the result files into `docs/scoreboard/scoreboard.json` (for the
   website) and `docs/scoreboard/README.md` (readable on GitHub).
3. **Graded by patterns, never by a model.** `expected.yaml` holds, per scenario, what is broken and
   a few patterns that the one-line root cause must all match. For the 38 open-set scenarios the
   patterns were written from the fault and ask for the thing itself (the file's name, the host).
   For the 18 of the gate the pattern is the rule engine's own sentence, so the rules cannot miss
   them. The page therefore counts the two sets apart and never adds them up: the open set is
   the score, the gate shows that nothing regressed. The patterns are the same for the rules and
   for every model. A right answer in unexpected words counts as missed, and the page prints the
   exact line so a reader can disagree. (An independent review found the first page adding the
   two into "46 of 56", and three open-set patterns loose enough to pass on a sentence that fits
   any missing file. Both are corrected.)
4. **Nothing is typed in.** A column exists only if its run was made. Without a model run the page
   says so and shows how to make one. Cost and tokens come from the run's own usage records.
5. **A run on a cluster that is not behaving does not count.** The runner times a pod that only
   exits, before and after the scan. Over 60 seconds, the result file is kept and marked, and
   `build` leaves it out of the table and says why. (Found the hard way: on a shared, overloaded
   Docker host the kubelet restarted crashed containers twelve minutes late and OOM kills showed
   as exit code 128.)
6. **The runner refuses clusters that are not local.** The scenarios break workloads. Local
   means the API server's address is this machine and the kubeconfig context is named the way
   kind, k3d, minikube or a desktop cluster names theirs: a tunnel to a real cluster is on
   127.0.0.1 too. The canary is a Job with a time to live, so nothing is left behind.

## Consequences
- The gate stays what it was: 18 scenarios whose fix command must also work. The scoreboard scores
  root causes only for the other 38.
- The score can go down when a scenario is added. That is the point.
- Pattern grading under-counts models that phrase a correct cause differently. We accept that for a
  number nobody can accuse of being graded by its own author's model.

## Limits, stated plainly
- The result files carry the two sets apart (`sets`) and no figure that adds them up, in the
  page and in the JSON.
- Single injected faults on a one-node kind cluster. Real incidents overlap.
- Several scenarios print their error from a shell script.
- ITBench is not run. Its SRE tasks need their own environment and licence review; a column for it
  is future work, and the page says so.
