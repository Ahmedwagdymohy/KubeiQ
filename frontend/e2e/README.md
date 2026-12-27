# Smoke Test

One Playwright test walks the path a new user takes: sign in, Welcome, an investigation, an
issue, the object behind it. CI runs it against a kind cluster (`.github/workflows/ci.yml`,
job `e2e`).

To run it yourself you need a fresh KubeiQ (empty database) with one local cluster that has
`examples/broken-workloads` applied:

```bash
kind create cluster --name kubeiq-e2e --kubeconfig /tmp/kubeiq-e2e.kubeconfig
KUBECONFIG=/tmp/kubeiq-e2e.kubeconfig kubectl apply -f examples/broken-workloads/

# API on :8000 with an empty database and a key you choose
cd backend && KUBEIQ_DATA_DIR=$(mktemp -d) KUBEIQ_DATABASE_URL=sqlite+aiosqlite:///$(mktemp -d)/kubeiq.db \
  KUBEIQ_MASTER_KEY=local-smoke-key KUBEIQ_KUBECONFIG=/tmp/kubeiq-e2e.kubeconfig \
  uv run uvicorn kubeiq.main:app

# App on :3000
cd frontend && pnpm dev

# The test (PW_CHANNEL=chrome uses the Chrome on your machine instead of a download)
cd frontend && KUBEIQ_MASTER_KEY=local-smoke-key PW_CHANNEL=chrome pnpm exec playwright test
```

`map-graph.spec.ts` checks how the Cluster Map groups and simplifies, with graphs of 5,000 objects
and printed times. It needs no browser and no KubeiQ:
`pnpm exec playwright test e2e/map-graph.spec.ts`.

`columns.spec.ts` (column widths) and `overview-layout.spec.ts` (the user's arrangement of the Overview)
check their logic the same way, and `helm.spec.ts` checks how a Helm release and its objects are described.

Set `KUBEIQ_SHOTS=/some/folder` to save a screenshot of every step.
