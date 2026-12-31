# Upgrade Advisor

Upgrade Advisor shows what stands between a cluster and its next Kubernetes version. It reads
the cluster and changes nothing. It needs no AI model.

Open **Upgrade Advisor** in the sidebar. Pick the version to upgrade to: the next one by default,
or up to three ahead to see what is coming.

You need read access to the whole cluster.

## What It Checks

### Objects Written With Old API Versions

Kubernetes removes old API versions. An object written with one keeps running after the upgrade,
because the cluster stores it in the new version. The break comes later, when Helm or
`kubectl apply` sends the old manifest again and the API server refuses it.

Upgrade Advisor finds these before the upgrade. For each object it shows the old version, the
release that removes it, the version to move to, and who wrote it: Helm, kubectl, Argo CD or an
operator. Fix it in the source (the chart or the manifest), then apply it again.

It reads this from each object's `managedFields`, so it works without access to Helm's release
records.

### Old API Versions Still Being Called

The API server counts requests to deprecated APIs. Upgrade Advisor shows that list. It catches
controllers, pipelines and scripts that no manifest shows.

This needs one extra permission for the account KubeiQ uses:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: kubeiq-apiserver-metrics
rules:
  - nonResourceURLs: ["/metrics"]
    verbs: ["get"]
```

Bind it to KubeiQ's account. Without it the check is listed under **Not Checked**.

### Add-ons

Upgrade Advisor recognises common add-ons from their images and shows the version it found.

| Add-on | What it says |
|---|---|
| Cluster Autoscaler | Its minor version must match the cluster's |
| kube-proxy | Must stay within the version skew Kubernetes allows |
| metrics-server | Whether its version supports the cluster |
| ingress-nginx | For your information: the Kubernetes project stopped maintaining it in March 2026. It keeps working, with a link to the announcement |
| cert-manager, Karpenter, Argo CD, Istio, Cilium, Calico, KEDA, ExternalDNS, AWS Load Balancer Controller, kube-state-metrics | The version found. KubeiQ gives no verdict where it has no certain rule: check the project's own documentation |

When several workloads run an add-on's image, the one in the worst state is shown.

### Nodes

A kubelet may be up to three minor versions older than the API server (two for a kubelet older
than 1.25) and never newer. Nodes that would fall outside that after the upgrade are listed.

### Support

On Amazon EKS, Google Kubernetes Engine and Azure Kubernetes Service, a version that leaves
standard support can cost more. Upgrade Advisor recognises the provider and links to its support
calendar. It shows no dates and no prices of its own.

KubeiQ carries a table of those dates and prices that nobody has yet read against the providers'
pages. To see it anyway, set `KUBEIQ_UPGRADE_PROVIDER_DATES=true`. The page then says which month
the table is from and tells you to check your provider.

## Reading the Verdict

- **Blocks the upgrade**: fix it first.
- **Needs a look**: works on the version you picked and breaks later, or needs your judgement.
- **For you to check**: KubeiQ has no rule. Follow the link.
- **Not Checked**: something KubeiQ could not read, with the reason. The verdict is never green
  while this list has an entry.

What ends up under Not Checked:

- A kind KubeiQ may not list.
- Node versions, when KubeiQ could not read the kubelet version of a node or the cluster listed no
  nodes.
- Everything, when the cluster answered "not found" for every kind KubeiQ asked for. A proxy in
  front of the cluster does that; a cluster does not.
- The objects of a kind after the first 5,000, and add-ons among Deployments or DaemonSets after
  the first 5,000.
- The count of calls to deprecated APIs, when KubeiQ may not read it, or when the API server's
  metrics page did not arrive within 30 seconds or was larger than 64 MiB. Reviews and events leave no
  object behind, so for those the count is the only check, and the page says that too.

An object whose only trace of an old version is the note `kubectl apply` left on it is shown as
**Needs a look**, not as a blocker: whoever writes it today uses a current version.

The answer is kept for one minute per cluster and version, so reloading the page does not read
the cluster again.

## Limits

- The list of removed APIs follows the Kubernetes deprecation guide as it stood on 2026-12-31 and
  covers Kubernetes up to 1.32. The page shows that day and links to the guide. For later
  versions, trust the calls the API server counts and the release notes.
- The rules for ingress-nginx, Cluster Autoscaler, kube-proxy and metrics-server were compared with
  the pages they link to on the same day. For other add-ons KubeiQ shows the version it found and
  has no rule.
- PodSecurityPolicy objects are looked for on clusters that still have the kind (1.24 and older).
- A manifest that was never applied to the cluster is not seen.
- KubeiQ does not run the upgrade.

## Not Tried on the Real Thing

Upgrade Advisor is marked **Preview**. It was run against a local test cluster. Detection of
EKS, GKE and AKS is covered by tests and was not run on those services.
