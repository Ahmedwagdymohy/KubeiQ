# Policy Management

Find it under **Cluster Security**, tab **Policies**. It shows the admission policies a cluster
has, what breaks them, which exceptions are open, and writes new policies for you to review.

KubeiQ reads policies. It never installs a policy engine and never applies a policy.

## What It Reads

| Engine | What is read |
|--------|--------------|
| Kyverno | `ValidatingPolicy` and the other new kinds, the older `ClusterPolicy` and `Policy`, policy reports, exceptions |
| OPA Gatekeeper | Constraints and what its audit found |
| Kubernetes itself | `ValidatingAdmissionPolicy` and its bindings (Kubernetes 1.30 and newer) |

Each policy shows what it does:

| Shown | Meaning |
|-------|---------|
| Refuses | Objects that break it are not created |
| Warns | The person creating the object sees a warning |
| Reports | Nothing is stopped; violations are recorded |
| Not bound | A `ValidatingAdmissionPolicy` without a binding. It does nothing yet |

Open a policy to see the objects that break it. Kubernetes' own policies do not report
violations, so their count says **Not reported**.

If the tab says KubeiQ may not read the policies, apply the read-only role again:

```bash
kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-readonly.yaml
```

## Exceptions

An exception lets some pods break a policy. One that never ends becomes a hole nobody remembers.
**Exceptions** lists every Kyverno exception with its end:

| Shown | Meaning |
|-------|---------|
| Ended | Past its end. Kyverno removes exceptions that carry its TTL label; if it is still listed, check Kyverno's cleanup controller |
| Never ends | No end is set. Decide whether it is still needed |
| Ends soon | Within 14 days |
| Ends | Later than that |

To write one, choose **Exception** on a Kyverno policy and give the namespace, the pods, a reason
and the number of days (90 at most). The file carries Kyverno's `cleanup.kyverno.io/ttl` label,
so Kyverno deletes it on that day.

## Draft a Policy

Choose a policy, the engine to write it for, and whether it should refuse or only report:

| Policy | What it requires |
|--------|------------------|
| No privileged containers | `privileged` is not set to true |
| Containers run as a non-root user | `runAsNonRoot: true` on the pod or every container |
| No host network, PID or IPC | The pod does not share the node's namespaces |
| Every container has a memory limit | `resources.limits.memory` is set |
| Images name a version | No image without a tag or tagged `latest` |
| Images are named by digest | Every image is `name@sha256:...` |
| Images come from your registries | Every image starts with one of the prefixes you give |
| Pods carry your labels | The labels you name are present |

- For Kyverno, KubeiQ writes a `ValidatingPolicy`. It does not write the older `ClusterPolicy`.
- For Kubernetes itself, it writes a `ValidatingAdmissionPolicy` and its binding. No engine needed.
- A draft only reports unless you choose otherwise, and leaves out system namespaces.

Copy the file into the repository that holds your manifests. When a Git repository is connected
to KubeiQ, **Open a pull request** does that for you. Start with reporting, read what the policy
finds for a week, then switch it to refusing.

## Limits

- Gatekeeper policies are shown but not drafted.
- Violations appear after the engine has reported them. For Kyverno this needs its reports
  controller.
- Test a draft with `kubectl apply --dry-run=server -f <file>` before merging it.
