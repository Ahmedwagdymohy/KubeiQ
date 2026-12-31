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
| ingress-nginx | Retired by the Kubernetes project in March 2026: plan a move |
| cert-manager, Karpenter, Argo CD, Istio, Cilium, Calico, KEDA, ExternalDNS, AWS Load Balancer Controller, kube-state-metrics | The version found and a link to the project's own table. KubeiQ gives no verdict where it has no certain rule |

### Nodes

A kubelet may be up to three minor versions older than the API server and never newer. Nodes
that would fall outside that after the upgrade are listed.

### Support and Cost

On Amazon EKS, Google Kubernetes Engine and Azure Kubernetes Service, staying on an old version
costs more. Upgrade Advisor shows when standard support ends for your version and about how much
more the cluster costs per month after that.

The dates and prices are a table inside KubeiQ. The page shows the month it was last checked and
links to the provider's calendar. For a version the table does not have, it says so and gives no
date.

## Reading the Verdict

- **Blocks the upgrade**: fix it first.
- **Needs a look**: works on the version you picked and breaks later, or needs your judgement.
- **For you to check**: KubeiQ has no rule. Follow the link.
- **Not Checked**: something KubeiQ could not read, with the reason. The verdict never says
  "nothing found" without naming these.

## Limits

- The list of removed APIs covers Kubernetes up to 1.32. For later versions, trust the calls the
  API server counts and the release notes.
- A manifest that was never applied to the cluster is not seen.
- KubeiQ does not run the upgrade.

## Not Tried on the Real Thing

Run against a local test cluster. Detection of EKS, GKE and AKS and their support dates are
covered by tests and were not run on those services.
