# 0035 — Scans on a schedule, node checks and runtime alerts, without KubeiQ starting anything in a cluster

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
Phase 3 of Cluster Security (docs/requirements/09) needs scans that run without anyone, word of what
is new, the CIS checks of the nodes and what happens while containers run.

A nightly scan is only of use if "new" can be believed. Scanners fail, get updated and download new
rules by themselves, and each of these can make a hundred old problems look new. The other two must
run inside the cluster with deep access to the nodes, which KubeiQ, read-only by default (ADR 0009),
must not start. What they report is written, in part, by whatever runs in a container.

## Decision

### Scheduled scans
1. **Per cluster, off by default, set by admins**, recorded in Activity: daily or weekly at an hour in
   a time zone, or every 1 to 168 hours. Only clusters in a project are scanned (ADR 0012).
2. **The database is the scheduler's memory.** It holds when each cluster is due. Every process looks
   twice a minute, and the one whose update moves that time on starts the scan. A unique index allows
   one running scan per cluster, whoever starts it. No broker, no leader.
3. **Missed runs are made up for once**: the next time is counted from now, not from the last one.
   A scheduled scan cut off by a restart waits for its next time.
4. **Spread out**: each cluster has its own place in the half hour after the chosen time, from a hash
   of its id. At most two scheduled scans run together, and one starts per look.
5. **A running scan gives a sign of life** every 20 seconds. One without for two minutes is marked as
   failed. Before, every start of KubeiQ failed all running scans, also those of another process.
6. **When a scan cannot start, the page says why.** An unreachable cluster is tried again in an hour.

### History
7. **The newest 10 completed scans stay whole. After that one scan a day is kept for 90 days, with its
   score and counts only**; its findings, vulnerabilities, controls and AI summary are dropped. Failed
   scans are counted apart (10), so bad nights do not push out good results.

### What is new
8. **New means: the same scanner, in the same version, looked before and did not report it.** Each
   scanner is compared with the last whole scan in which it worked. So the first scan has nothing
   new; an updated scanner is not compared; one that fails today fixes nothing, and one that failed
   last night does not flood today.
9. **Rules that changed on their own** (Trivy's checks, Kubescape's frameworks) count only for checks
   that were known before.
10. **Findings are compared by object and check**, vulnerabilities by workload, CVE and package. A CVE
    that moves along to an image's next version is not new; one published yesterday for the same
    image is. Images that could not be scanned are not judged, in either direction.
11. **What was not compared is said** beside the result. A severity that changed is not "new".

### One message
12. **`security.new` is a notification rule like the others**, on by default: one message for each
    scan with new critical findings or new critical vulnerabilities that have a fix, with the counts
    and the first three. Channels per cluster, mutes and quiet hours apply.
13. **It waits in an outbox table** (`notifications/outbox.py`), because a finished scan has no "still
    on" for the alert engine to follow. Written with the scan's results, sent by the process that
    marks it, held through quiet hours, dropped after a day.

### Node checks
14. **An admin installs kube-bench; KubeiQ only reads.** `deploy/kube-bench.yaml` is a CronJob with one
    pod per node in a namespace of its own. It gets the host's processes and six read-only folders
    (seven on GKE), one capability (`DAC_READ_SEARCH`), no privileged mode, no Kubernetes token and a policy without
    any network. etcd's data is not mounted, because it holds every Secret; the two checks that need
    it are shown as not checked.
15. **The result is read from the pods' logs.** The read-only role already allows that, so there is no
    new permission, and nothing in the cluster may write to KubeiQ. A ConfigMap would need a token
    with write access in the pod that sees the node.
16. **KubeiQ knows no digest for the image and says so.** The manifest has a placeholder Kubernetes
    refuses, the page tells how to look the digest up, and only an image with a digest is accepted.
    The install command names the cluster's Kubernetes version. kube-bench picks the benchmark by it and
    cannot ask, having no network and no token: it would assume 1.18. A report made that way is refused.
17. **The report is untrusted**: whoever may create pods in that namespace can write one. 4 MB, 1,000
    checks and 100 nodes at most; the node's name comes from Kubernetes; texts are cleaned, cut and
    redacted; values read on the node are dropped. No model gets its words.
18. **Not a failure when it does not apply.** Checks of the control plane count on control plane nodes
    only. On GKE, EKS and AKS they are one line, "the cloud provider runs the control plane". Results
    older than 3 days do not count. Kubescape's host scanner is not used: it installs a DaemonSet.
19. kube-bench has no severities. Those about who may sign in, and about encryption, are high, the
    rest medium. None is critical, so none sends a message at night.
20. **Node results need access to the whole cluster**, like cluster roles.

### Runtime alerts
21. **Falco is a source of Alert Intake** (ADR 0024) through falcosidekick's webhook, with the source's
    secret in a header; that webhook has no signature. Falco events passed on by Alertmanager are
    recognized too. KubeiQ does not install or run Falco.
22. **A security event is not a broken workload.** It gets the state `recorded`: Cluster Doctor does not
    scan for it, so nobody reads "no problem found" under an intruder. Falco does not say when
    something is over, so KubeiQ does not either, and Alertmanager's "resolved" is ignored.
23. **Repeats are one alert** by rule, cluster, namespace, workload and container. The first text and
    the newest different ones are kept: how it began and where it got to.
24. **What it says is an attacker's.** Command lines are redacted for passwords given as options, too.
    They are shown as text with a warning, never as something to copy, and are not in channel messages.
    They cannot make KubeiQ take an alert for its own.
25. **The model may comment, only where the source allows it**: once per alert, 20 an hour. It gets the
    alert as data and can say how soon to look, what it may mean and what to check. It has no way to say
    "harmless"; replies that do, or that carry links or commands, are dropped. Nothing it says changes
    the priority or whether an alert is shown or sent.
26. **Posting critical ones is a rule of its own**, `runtime.alert`, off by default, at most 10 an hour.
27. Alerts about a node need access to the whole cluster, others follow the namespace.

## Consequences
- Scheduling, comparison and all results are core. Scheduled compliance reports and exports stay `ee/`.
- Installations that saved their notification rules before keep them: `security.new` is on by default
  only where the rules were never changed.
- After an update of KubeiQ that brings a new scanner version, one scan reports nothing as new for that
  scanner. What appeared in that very interval is in the list, without the mark.
- If KubeiQ gets to read more of a cluster than before (a wider role), the scanners' findings there show
  as new once.
- After nodes are added, the install command has to be run again, or the new ones may have no result.
  After a Kubernetes upgrade too, or the checks are those for the version before.
- The limit of two scheduled scans is counted in the database without a lock: two processes can exceed
  it by one for a moment.
- Anyone who may create pods in the node checks' namespace can forge a node's result. That namespace
  should be the admins'.
