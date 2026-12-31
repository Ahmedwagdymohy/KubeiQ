# 0071 — Runtime-aware ranking reads Kubescape's node agent; KubeiQ ships no sensor

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0016 (security scanners), ADR 0035 (KubeiQ reads what an admin installed)

## Context
A scan lists every known vulnerability in every image. Most are in packages the workload never
loads. Commercial products rank by "in use" with their own eBPF sensors, and that mark is the main
thing they sell. KubeiQ's own Agent is read-only and unprivileged on purpose (ADR 0017).

The Kubescape operator (Apache-2.0) has a node agent that records what each container opens and
runs, and it keeps, per workload, the vulnerabilities in the packages that were loaded.

## Decision
1. **KubeiQ reads, it does not sense.** When the cluster serves the API group
   `spdx.softwarecomposition.kubescape.io`, a scan reads the Application Profiles (which workloads
   were watched) and the "filtered" vulnerability manifests (what is loaded) with the read-only
   role. No eBPF, no new privilege for KubeiQ or its Agent.
2. **KubeiQ never installs the node agent.** It is a privileged DaemonSet. Cluster Security shows
   the Helm command, complete for that cluster, and the admin runs it. Like kube-bench (ADR 0035).
3. **Three answers, per workload.** A vulnerability is *loaded* when Kubescape lists it for a
   workload that runs the image, *not loaded* when Kubescape has a list for that workload and it
   is not on it, and *not known* otherwise. Over the workloads of an image: loaded if any loads
   it, not loaded only if every one is known not to.
4. **Ranking.** Vulnerabilities nothing loads come after all others; among the rest, loaded ones
   lead within their severity. A critical CVE that is not loaded no longer raises the risk of
   its workload's findings. "Not known" changes nothing, so a cluster without the node agent
   ranks exactly as before.
5. **Severity is never rewritten.** The mark is a second column. An unloaded critical is still a
   critical: it can be loaded tomorrow by a code path that did not run during the learning period.
6. **Per reader.** The mark of a vulnerability is stored per namespace, from that namespace's
   workloads only, so nobody learns what another team's workload loads.
7. **Matched by vulnerability id** (and its other names, such as a GHSA for a CVE) and workload.
   Trivy and Grype name packages differently, so package names are not compared.

## Revised 2026-12-31, after an independent review
"Not loaded" moves a vulnerability below everything else, so it must not be said from half a
list. A workload's lists are used only when the agent has finished its profile (and the profile
is stored in the workload's own namespace), no list says it is unfinished, every list was read
and none is longer than KubeiQ reads. Otherwise the workload is "not known", which keeps the
place its severity gives it. A vulnerability manifest carries its workload only in labels, in
Kubescape's own namespace: KubeiQ trusts those as it trusts Kubescape, and a profile in the
workload's namespace must agree before anything is lowered. Whether real manifests carry a
status of their own was not checked against a real node agent: one without a status counts
through its profile.

## Revised again 2026-12-31, after the second round of that review
- **Only a profile that is `completed` and `complete` counts.** "ready" is a profile still
  learning, and a completion of "partial" means the agent missed the start of the container.
  A profile that does not say both is not finished for KubeiQ.
- **A list speaks for its own image only.** Lists are kept per workload and image (the
  `kubescape.io/image-tag` and `image-id` of the manifest), never merged per workload: a
  sidecar without a list of its own is "not known", not "not loaded". A list that does not
  say which image it is about leaves the whole workload "not known".
- **None of Kubescape's label names and status values were checked against a real install.**
  They are taken from its source and documentation. Where they differ, the result is "not
  known" for everything, never a wrong "not loaded". Checking them on a cluster with the node
  agent is open, and the feature stays Preview until it is done.

## Consequences
- The read-only role gains `get, list` on three kinds of that API group. Clusters connected
  before need the role applied again for the mark to appear; the scan says so when it is refused.
- Manifests are read one by one (a list has no content): at most 400 per scan.
- What "loaded" means is Kubescape's definition and its learning period. KubeiQ states the source
  on the page.
- **Not tried on a real cluster.** The reader is written from Kubescape's documented objects and
  tested against fixtures. The agent's overhead on small clusters is not measured.
