# Scoreboard Scenarios

38 workloads, each broken in one known way, in the `kubeiq-eval*` namespaces. Together with the 18
in [`../broken-workloads`](../broken-workloads) they are the set behind the
[KubeiQ Scoreboard](../../docs/scoreboard/README.md).

`expected.yaml` lists, for each one, what is broken and the patterns a root cause must match to
count. The patterns describe the fault; they are the same for the rules and for every model.

Use a throwaway local cluster only. These break on purpose.

```bash
kind create cluster --name kubeiq-scoreboard --kubeconfig /tmp/kq-scoreboard.kubeconfig
cd backend
uv run python -m tests.e2e.scoreboard run --kubeconfig /tmp/kq-scoreboard.kubeconfig --apply
uv run python -m tests.e2e.scoreboard build
kind delete cluster --name kubeiq-scoreboard
```

To add a scenario: add its manifest here, add its entry to `expected.yaml` from what you broke
(before you look at what KubeiQ says), and run again. The score may go down. That is fine.
