# Map and Namespaces

## Group the Cluster Map

**Group by** in the toolbar decides what one card stands for:

| Group by | A card is |
|----------|-----------|
| App | Objects connected to each other: a Deployment with its pods, Services, config and volumes |
| Namespace | Everything in a namespace (with **All namespaces**) |
| Node | The pods on one node. Pods no node has taken yet are under **Not scheduled** |
| App label | Objects with the same `app.kubernetes.io/instance` label, which Helm sets to the release name. The same name in two namespaces is two groups |

Click a card to open it. The path at the top left leads back. The grouping is part of the address,
so a link opens the same view.

The map also shows NetworkPolicies, Gateways, HTTPRoutes and GRPCRoutes, and the volume claims of a
StatefulSet. A cluster without the Gateway API simply has none of those.

## Show What Limits Network Traffic

**Network** in the toolbar turns on a layer: the second line of each card says who can reach the
workload.

| Label | Meaning |
|-------|---------|
| Open to all | No network policy selects it, or one does and allows everything |
| Outgoing open | Incoming traffic is limited, outgoing is not |
| Partly open | Policies cover only some of its pods |
| Limited, Closed | Only what its policies allow, or nothing |
| Node network | It uses the node's network, which network policies do not cover |
| Not known | KubeiQ cannot tell. The line under the toolbar says why |

Click a workload for both directions, the policies by name and, with Istio, mutual TLS. The same data
is a table in [Cluster Security](cluster-security.md#network).

## Large Clusters

With more than 1,000 objects, **All namespaces** opens grouped by namespace and refreshes every 30
seconds instead of 10. One level draws at most 300 cards, the ones with problems first, and the map
says how many it left out. Search, **Problems Only** or opening a group shows the rest. **Expand
All** is available up to 600 objects.

## Namespace Overview

The first entry of the kind list in Cluster Manager shows one namespace on a page:

- Workload health: the same counts as on Overview and in Cluster Doctor
- CPU and memory used, against the limits, or against the requests while some container has no limit
- ResourceQuotas and how full they are, and the default limits from LimitRanges
- Recent warnings, and links to Cluster Doctor, the map, the timeline and the objects

With **All namespaces** it lists them, the ones with problems first. Usage needs metrics-server;
without it the page says so and shows requests and limits only.
