# 0057 — Accepted risks that expire, fixes that close many results, and reading reports already in the cluster

- **Status:** Accepted
- **Date:** 2026-12-31

## Context
Cluster Security (ADR 0016, 0032, 0035) gives a ranked list. Small teams still drown in it for three
reasons. Some findings are known and will stay for a while, and there was no way to say so. One change
often closes many results (one image update, one setting in a chart), but the list showed each result
on its own. And many clusters already run Trivy Operator, Kyverno or the Kubescape operator, whose
results KubeiQ ignored.

The plan also asks that scanner images are pinned by digest and their signatures verified.

## Decision

### Accepting a result
1. **An acceptance has who, when, why and until when.** The reason is required. The date is required
   and at most 365 days away. There is no "forever".
2. **Nothing is hidden.** An accepted result stays in the scan and in every list, marked. It is left
   out of the open counts, "Highest risk", "Fix these first", the AI summary and the messages. The
   page says how many are accepted, and the **Accepted** tab lists each acceptance with what it covers.
3. **It is applied when results are read**, never stored with the scan. So an acceptance that
   expires is open again by itself, without a job, and one made today marks yesterday's scan.
4. **What it is about:**
   - A finding: the object (kind, name, namespace) and the checks that reported it, as `tool:id`. A
     later finding is covered while it is on that object, **at least one of those checks still
     reports it**, and it is **not more severe** than when it was accepted. So a scanner that fails
     for a night does not reopen it, and a rise to critical does.
   - Or, when asked for, the same checks on **every object of one namespace**. Never a whole
     cluster.
   - A vulnerability: the CVE and the **image without its tag or digest**, in one namespace or
     wherever it runs. A new tag that still has the CVE stays accepted until the date. The same CVE
     in another image was never accepted.
5. **The permission is `edit`** in the namespace of the object (the whole cluster for objects
   without a namespace, and for an image "wherever it runs"). Accepting a risk is a decision about
   the object, so it belongs to who may change it. Viewers and personal API tokens cannot. No new
   permission name, so custom roles (ADR 0036) need no change. Ending one early needs the same.
   Nothing in the cluster changes, so it does not wait for the Cluster Changes switch (ADR 0009).
6. **Every acceptance and every early end is in Activity** (`security.accept`,
   `security.accept.end`). An ended row stays in the table with who ended it. Rows go 400 days after
   they ended. At most 2,000 active ones per cluster.
7. **The score does not change.** It is the scanners' compliance score, and an accepted risk is still
   a failed control.

### Fixes that close many results
8. **Two kinds of group, worked out by rules:**
   - an image: all its vulnerabilities that have a fix. One rebuild or one newer tag closes them.
   - a setting: the same field (`runAsNonRoot`) on many objects, or the same check where a finding
     names no field.
9. **Ranked by what they close**: critical results first, then high ones, then the summed risk.
   Accepted results and Kubernetes' own objects are left out.
10. KubeiQ does not know an image's base image, so it says "update this image", not which base.

### The weekly digest
11. **For each cluster, the five groups that rank highest**, from its latest scan if that is at most
    14 days old. No model.
12. **It is a notification rule, `security.digest`, off by default.** An admin turns it on and sets
    the day, hour and time zone on the Cluster Security page; the same switch shows under When to
    Alert. Channels per cluster, mutes and quiet hours apply.
13. **Sent through the outbox** (ADR 0035), keyed by cluster and the day it was due, so several
    processes send one. The time is kept in `security_digests` and claimed like a scheduled scan.

### Reports that are already in the cluster
14. **KubeiQ reads, with its read-only role, and installs nothing:**
    - Trivy Operator: `VulnerabilityReport`, `ConfigAuditReport`, `RbacAssessmentReport`,
      `InfraAssessmentReport` and their cluster-wide kinds.
    - Policy reports (`wgpolicyk8s.io` and `openreports.io`): what Kyverno and others write. Results
      `fail` and `warn` become findings.
    - Kubescape operator: `WorkloadConfigurationScan`.
15. **`ExposedSecretReport` is not read**, and the role does not allow it: it quotes what it found.
16. **They join the same list.** A report about a ReplicaSet or a Job is put on the Deployment or
    CronJob that owns it. The same field on the same object from several scanners is one finding. The
    same CVE in the same package of the same image is one row that names every scanner.
17. **Each result names its scanner and version.** For KubeiQ's own scanners that is the pinned
    version. Trivy Operator writes its version into each report. Kyverno and the Kubescape operator do
    not, so KubeiQ shows the version label of their Deployment, or nothing.
18. **A report is untrusted text**: whoever may create one chooses what it says.
    - A report in a namespace can only speak about that namespace.
    - Names must look like Kubernetes names, texts are cleaned, cut and redacted, links other than
      `https://` are dropped.
    - It can add a finding. It cannot remove one, lower one, or change a score.
    - When a scanner KubeiQ ran reports the same problem, the title and text are that scanner's.
    - No model gets a report's words: it gets the check's number and the object.
19. **Old roles keep working.** A scan goes on and says which reports it may not read. The role in
    `deploy/rbac` gains these kinds, so connected clusters need the role applied again.

### The scanners' own supply chain
20. **No scanner image is pulled.** KubeiQ downloads two release archives, Trivy and Kubescape, and
    checks each against a SHA-256 that is in KubeiQ's code (ADR 0016). That pin is the trust anchor: a
    changed archive is refused whoever signed it. The page now shows the version and the start of
    that checksum, and says when an admin provided the binary instead.
21. **Signatures are not verified at run time.** A cosign check of the archive would add nothing to
    a pinned checksum at download time. Its place is the moment a maintainer changes a pin. That step
    is not automated yet.
22. kube-bench is the one image involved, and an admin installs it by digest (ADR 0035).

## Consequences
- The open count can drop without any result disappearing: the difference is the accepted count.
- An acceptance for a namespace covers objects created later in that namespace. That is what was
  asked for, and the Accepted tab shows how many it covers.
- Anyone who may create report objects in a namespace can add findings there. They cannot hide any.
- A cluster that runs Trivy Operator shows vulnerabilities of images KubeiQ's own Trivy could not
  read. They are never called "new", because Trivy did not look before either.
- After Trivy Operator or the Kubescape operator is installed, findings gain a check from it. Existing
  acceptances keep covering them, because one of the accepted checks still reports them.
- The digest needs the scheduler (`KUBEIQ_SECURITY_SCHEDULE`, on by default).
- Not tried on the real thing: a real Trivy Operator, Kyverno and Kubescape operator install. The
  readers were tried on a kind cluster against report objects created by hand in the documented
  shapes. The Kubescape operator's vulnerability manifests are not read.

## Amended 2026-12-31
After a security review, three changes to accepting a result:

- **A whole namespace needs an admin.** Decision 5 let anyone with `edit` in a namespace accept the
  same checks on every object there, present and future, for up to a year. That hides more than
  the person can see when they decide, so it is now for admins. One object, and a vulnerability in
  one namespace, stay with `edit`. Ending one early stays with `edit` too: it only opens results
  again.
- **A finding is always named by its key.** A request without one is refused. It used to match the
  first finding of the scan that had no key.
- **Ending one and forgetting a cluster look only at this organization's rows**, like every other
  read of the table.

