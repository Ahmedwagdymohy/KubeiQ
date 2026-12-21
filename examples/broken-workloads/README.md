# Broken Workloads

Intentionally failing workloads for testing KubeiQ diagnoses. Everything lives in the `kubeiq-demo` namespace.

| File | Failure | Expected root cause |
|------|---------|---------------------|
| `crashloop-missing-env.yaml` | CrashLoopBackOff | `DATABASE_URL` env var missing |
| `image-pull-bad-tag.yaml` | ImagePullBackOff | image tag does not exist |
| `oom-killed.yaml` | OOMKilled | memory limit (64Mi) too low |
| `selector-mismatch.yaml` | Service without endpoints | selector `app=checkut` vs pod label `app=checkout` |
| `pending-insufficient-cpu.yaml` | Pending | requests 64 CPUs, no node fits |
| `readiness-probe-failure.yaml` | Not ready | probe targets port 8081, app listens on 80 |
| `missing-secret-key.yaml` | CreateContainerConfigError | Secret `billing-db` has no key `password` |
| `init-container-crash.yaml` | Init:CrashLoopBackOff | init container cannot resolve `postgres-orders`: no Service with that name |
| `failed-job.yaml` | Job failed | the migration's own error line is quoted, with a command to run the Job again (a model explains further) |
| `crashloop-unknown-error.yaml` | CrashLoopBackOff | the config validation error is quoted and the mounted ConfigMap named (a model finds `queue.concurrency: 0`) |

```bash
kind create cluster --name kubeiq-dev
kubectl apply -f examples/broken-workloads/
# clean up
kubectl delete namespace kubeiq-demo
```

## The Gate

`expected.yaml` lists, for each file, the root cause KubeiQ must find **with no AI model** and the
fix command it must offer. `backend/tests/e2e/test_examples.py` applies the workloads to a kind
cluster, checks every diagnosis, runs the suggested fixes and waits for the workloads to recover.
CI runs it on every change; a new example needs an entry in `expected.yaml`.

```bash
kind create cluster --name kubeiq-e2e --kubeconfig /tmp/kubeiq-e2e.kubeconfig
cd backend && KUBEIQ_E2E_KUBECONFIG=/tmp/kubeiq-e2e.kubeconfig uv run pytest tests/e2e -v
```

The test refuses to run against anything but a local cluster: it creates and changes workloads.
