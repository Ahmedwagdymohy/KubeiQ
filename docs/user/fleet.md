# Fleet: Search, Inventory and Compare

**Fleet** in the sidebar is about all your clusters at once. It has three views: **Inventory**,
**Search** and **Compare**. Everything is read from the clusters when you ask, so it is as current
as the clusters themselves. Nothing here changes a cluster.

Fleet works with the clusters of your projects, like every list in KubeiQ. It is part of the free
core and needs no AI model.

## Inventory

One row per cluster:

| Column | What it says |
|--------|--------------|
| Connection | How the cluster is connected: kubeconfig, token, cloud identity or the Agent |
| Kubernetes | The version of the API server |
| Runs on | GKE, EKS, AKS, OpenShift, K3s, kind and so on, when the cluster says so itself. **Not known** otherwise |
| Nodes | How many, and how many are ready when not all are |
| Workloads | Failing and degraded workloads, the same numbers as on Overview |
| Add-ons | How many add-ons were recognised |

Below it, **Add-ons** lists what runs in each cluster side by side. These rows are answered for
every cluster: ingress controller, network plugin, cert-manager, Argo CD, Flux, metrics-server and
Prometheus. Other add-ons KubeiQ recognises (CoreDNS, KEDA, Karpenter, Kyverno, Istio, External
Secrets, Velero and more) show when at least one cluster has them. A row is marked **Differs** when
the clusters do not agree, for example cert-manager 1.16 in staging and 1.14 in production.

How to read a cell:

| Cell | Meaning |
|------|---------|
| A version | The tag of the image the add-on runs |
| Version not known | The add-on is there, but its image has no version tag (`latest`, or a digest only) |
| Definitions only | Its custom resource definitions are installed and no workload of it was found |
| Not found | No Deployment, DaemonSet or StatefulSet in the cluster runs its image |
| Not known | KubeiQ could not read that cluster, or part of it. The reason is under the cluster's name |

KubeiQ recognises an add-on by its image, never by a name alone, and does not guess. Two limits
follow from that, and one detail:

- An add-on your cloud runs outside the cluster (a managed ingress or a managed Prometheus) shows
  as **Not found**
- An add-on that runs from a private copy of the image under another name is not recognised
- Flux installed without its version label shows the version of its source-controller, and says so

The inventory is kept for a minute. **Refresh** reads the clusters again.

Nodes and add-ons belong to the whole cluster. If your projects give you only some namespaces of a
cluster, you see its row and version, and **Not known** for the rest.

## Search

Type at least two letters of a name. KubeiQ looks in every cluster of your projects and lists what
matches: the exact name first, then names that start with what you typed.

Narrow it with:

- **Kind**: one of the kinds the search covers
- **Namespace**: only that namespace, in every cluster that has it
- **Label**: `app=web`, or `app` for any value. Several with commas. A label alone, without a name,
  works too

Click a name to open the object in Cluster Manager. The search also opens from the command palette
(Ctrl+K): type a name and choose **Search every cluster**.

What the search covers: Deployments, StatefulSets, DaemonSets, CronJobs, Jobs, Pods, Services,
Ingresses, ConfigMaps, Secrets, volume claims, ServiceAccounts, autoscalers, NetworkPolicies,
Namespaces, Nodes, volumes and custom resource definitions. Custom resources themselves are not
searched; browse them in Cluster Manager.

Good to know:

- You find only what you may read. With some namespaces of a cluster, you get those namespaces and
  no cluster-wide objects (Namespaces, Nodes, volumes)
- Secrets are found by name. KubeiQ reads their names and never their values
- At most 200 results are listed. The page says when there are more
- A cluster gets 10 seconds to answer. One that is slow or unreachable is named above the results
  with the reason, and the others still answer
- Results are kept for 20 seconds, so a pod created a moment ago can take that long to show

## Compare

Pick two clusters and a namespace. KubeiQ lists every object that differs, then what only one side
has. **Show what is the same** adds the rest.

If the namespace has another name in the second cluster (`shop-staging` and `shop`), pick it under
**In (cluster)**. Two namespaces of the same cluster can be compared the same way.

What is compared:

| Object | Compared |
|--------|----------|
| Deployments, StatefulSets, DaemonSets, CronJobs | Images, replicas, resource requests and limits, environment variables, commands, probes, volumes, service account, placement, labels, update strategy, schedule |
| ConfigMaps | Keys, and the value of each key |
| Secrets | Only whether a Secret of that name exists on both sides |
| Services | Type, ports, selector |
| Ingresses | Class, hosts and paths, TLS hosts |
| Autoscalers | Target, minimum, maximum, metric targets |

What is ignored, because it differs without anyone having changed anything: status, managed fields,
ids, timestamps, hash labels that controllers add, and annotations written by kubectl, Helm and the
Deployment controller. Helm's release records are left out too.

**Values that may be secret are never shown.** An environment variable or ConfigMap key whose name
or value looks like a password, token or key is compared, and the page says **Differs, value
hidden**. Values longer than 120 characters or with several lines are compared and shown as
**Differs**. KubeiQ does not read what is inside a Secret, so two Secrets with the same name count as
the same.

### Compare one workload

In **Search**, a workload that exists in two clusters has **Compare** at the end of its row. It
opens the comparison of that workload alone, together with the ConfigMaps and Secrets its pods read
on either side. A Secret that staging mounts and production does not have shows as **Only in
staging**. The **x** beside the workload's name goes back to the whole namespace.

A comparison is an address: copy it from the browser to share it.

## When Something Is Wrong

| What you see | Why |
|--------------|-----|
| A cluster "was not searched" or "was searched in part" | It did not answer within 10 seconds, or cannot be reached. The reason follows. Check it under **Settings**, **Clusters** |
| "… could not be read in (cluster), so they are not compared" | KubeiQ's role in that cluster may not list that kind, or the list did not answer in time. Those objects are left out. They are not reported as missing |
| "Could not compare" | One of the two clusters does not answer at all |
| "Your projects do not allow you to view namespace …" | Compare needs read access to the namespace in both clusters |
| "Too many fleet questions at once" | Two of your searches, inventories or comparisons run at a time and six more wait. Wait for the ones that are running |
| A cluster shows "Did not answer in time" when others are slow | One person's questions read at most 6 clusters at the same moment, so that nobody keeps the others waiting. A cluster that waited behind slow ones can run out of time. Ask again |
| An add-on you know is installed shows **Not found** | It runs outside the cluster, or from an image under another name. See Inventory above |
