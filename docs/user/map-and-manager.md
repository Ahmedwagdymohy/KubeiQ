# Overview, Map and Tables

## Arrange the Overview

**Edit Layout** on Overview (on windows at least 1280 pixels wide) lets you put the cards where you
want them:

- Drag a card by its name to move it. With **Cards**, the clusters move the same way, and the sort
  becomes **My order**
- Drag the right edge of a card to make it wider or narrower. Double-click the edge for the usual width
- With the keyboard: Tab to a card's name or edge and use the arrow keys

Changes are saved for you as you make them and follow you to other browsers. Each card size (Glance,
Standard, Detailed, Full) keeps its own widths. **Reset Layout** brings the usual layout back. On
smaller windows the cards keep your order and use the usual widths, in one column on a phone.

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

A closed card shows its pods as dots, the ones with problems first: a red diamond is broken, an amber
square needs attention, a blue circle is healthy. After nine dots comes the number of the other pods.
Point at the dots to read the counts.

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

## Columns in Cluster Manager

**Columns** above a list shows, hides and reorders its columns. Drag the right edge of a header to
resize a column, or Tab to the edge and use the left and right arrow keys (with Shift for bigger
steps). Double-click the edge, or press Enter on it, and the column fits its content again. All of it
is saved for you, per kind. **Reset** in the Columns menu forgets it.

## Namespace Overview

The first entry of the kind list in Cluster Manager shows one namespace on a page:

- Workload health: the same counts as on Overview and in Cluster Doctor
- CPU and memory used, against the limits, or against the requests while some container has no limit
- ResourceQuotas and how full they are, and the default limits from LimitRanges
- Recent warnings, and links to Cluster Doctor, the map, the timeline and the objects

With **All namespaces** it lists them, the ones with problems first. Usage needs metrics-server;
without it the page says so and shows requests and limits only.
