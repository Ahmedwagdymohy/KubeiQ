# Scoreboard

The [KubeiQ Scoreboard](../scoreboard/README.md) shows how many root causes KubeiQ finds in
intentionally broken workloads: with its rules alone, and with an AI model on top.

It counts two sets apart:

- **Open set** (38 scenarios): written for the scoreboard. Each pattern was written from what is
  broken and asks for the thing itself, such as the file's name. This is the score.
- **Release gate** (18 scenarios): the workloads every release must pass. Their patterns are the
  rule engine's own sentences, so the rules find all 18 by construction. It guards against
  regressions and is not a measure of quality.

Every number on it comes from a run on a real cluster. A model is listed only when its run was
made, and nothing is graded by a model.

## Read It

- **Open set**, **Release gate**: how many one-line causes matched, in each set.
- **Answered by rules**: no model was called, so it cost nothing and took milliseconds.
- **Answered by the model**: the rules could not name the cause and the model did the work.
- **Every Scenario**: each miss shows the exact line KubeiQ gave, so you can judge it yourself.

## Run It Yourself

You need Docker, kind, kubectl and uv. The rules take about ten minutes.

```bash
export KQ=/tmp/kq-scoreboard.kubeconfig
kind create cluster --name kubeiq-scoreboard --kubeconfig $KQ
cd backend && uv sync
uv run python -m tests.e2e.scoreboard run --kubeconfig $KQ --apply
```

### Add Your Model

A local model, through Ollama:

```bash
uv run python -m tests.e2e.scoreboard run --kubeconfig $KQ \
  --model ollama/qwen2.5-coder:14b --api-base http://localhost:11434 --local
```

A hosted model. The key is read from the environment and never written to a file:

```bash
KUBEIQ_LLM_API_KEY=... uv run python -m tests.e2e.scoreboard run --kubeconfig $KQ --model openai/gpt-4.1
```

Then build the page:

```bash
uv run python -m tests.e2e.scoreboard build
kind delete cluster --name kubeiq-scoreboard
```

## When a Run Is Not Counted

The runner times a pod that only exits, before and after the scan. If the cluster needs more than
60 seconds for it, the machine is too busy: containers restart late and failures stop looking like
themselves. The result file is kept, and the page lists the run as left out. Run again when the
machine is quiet.

## Limits

- Single faults on a small cluster. Real incidents overlap and are noisier.
- A right answer in unexpected words counts as missed.
- The runner refuses any cluster that is not local: its address must be this machine and its
  context must be named as kind, k3d, minikube or a desktop cluster names theirs.
- The canary is a Job the cluster removes by itself two minutes after it ends.
- ITBench tasks are not run.
