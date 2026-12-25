# Cluster Security

Finds what is exposed in a cluster and what to fix first. Trivy and Kubescape do the scanning; KubeiQ
gives them read-only access without Secrets, merges what they find and ranks it by risk.

## Scan a Cluster

1. Open **Cluster Security** and choose the cluster at the top.
2. Select **Scan cluster**. You need access to the whole cluster. The first scan downloads the scanners
   and Trivy's vulnerability database.
3. Read **Overview** first, then **Findings**. Kubernetes' own objects are hidden until you select
   **Show Kubernetes' own**.

If you can see only some namespaces, you see the results for those.

## Network

**Network** lists every workload and what limits its traffic, as of the last scan. The
[Cluster Map](map-and-manager.md#show-what-limits-network-traffic) shows the same, read live.

- Kubernetes allows all traffic until a network policy selects a pod. Incoming and outgoing are
  separate: a policy for incoming traffic leaves outgoing traffic open.
- Policies work only when the cluster's network plugin applies them. KubeiQ says so when the plugin
  does not, or when it cannot tell.
- With Calico, its own policies count too. With Istio, **Mutual TLS** shows whether a workload
  requires encrypted traffic (**Required**) or also accepts plain text (**Optional**).
- **Not known** means KubeiQ could not read or fully evaluate something. The row says what.

To close a namespace, start with a policy that allows what must work, DNS included, on one workload.
A policy that denies everything stops name lookups too.

## Gatekeeper

With OPA Gatekeeper installed, **Compliance** lists its rules, what each does and how many objects
break it. The objects are in **Findings**, area **Policies**. Gatekeeper reports only the first
objects of each rule (20 unless you changed it), so the count can be higher than the list.

## Check Manifests

**Manifests** checks files before they reach a cluster. It needs no scan and no cluster.

- Paste Kubernetes YAML and select **Check YAML**, or select **Upload a File** (or drop one): YAML, JSON,
  Terraform (`.tf`), or a `.zip`, `.tar.gz` or `.tgz` with any of them, such as a Helm chart.
- The most is 5 MB, 1 MB for each file and 1,000 files.
- Each problem shows the object, the line and the fix. **Not Checked** lists files that were skipped, and
  why.
- A chart is checked with its default values. Terraform modules from outside the upload are not loaded,
  so what they create is not checked. Include local modules in the archive.
- To check a Git repository, download it as a ZIP and upload that.

KubeiQ deletes the files after the check, keeps no results and sends nothing to the AI model. Helm charts
and Terraform need Linux 5.13 or later on the KubeiQ server; plain YAML works on older kernels.

When you edit an object in Cluster Manager, **Check Security** under **Review the change** shows which
problems the edit adds. It is advice: you can still apply the change.

### Add KubeLinter

KubeiQ can run KubeLinter beside Trivy. Put a `kube-linter` program on the server (in the container, for
the Compose install) and set its path:

```bash
KUBEIQ_KUBE_LINTER_PATH=/opt/tools/kube-linter
```

## Scan Private Images

**Vulnerabilities** says how many images were not scanned, and which need credentials. To add them:

1. Open **Settings › Image Registries** as an admin.
2. Enter the registry's host as it is in the image name, such as `ghcr.io` or
   `registry.example.com:5000`. Docker Hub is `docker.io`.
3. Enter a username and a password or token. Create a token that can only read images.
4. Scan the cluster again.

| Registry | Username | Password |
|----------|----------|----------|
| GitHub (`ghcr.io`) | Your GitHub user | A token with `read:packages` |
| Docker Hub (`docker.io`) | Your Docker user | An access token, read-only |
| Google Artifact Registry (`<region>-docker.pkg.dev`) | `_json_key` | The whole JSON key of a service account that can read it |
| Amazon ECR (`<account>.dkr.ecr.<region>.amazonaws.com`) | `AWS` | The output of `aws ecr get-login-password`. It works for 12 hours |

The password is encrypted and never shown again. A scan sends it only to that host, and to the sign-in
service the registry names. The registry must use HTTPS with a domain name: addresses such as
`localhost` or `10.0.0.5` are refused. KubeiQ never reads the pull secrets in your clusters.

## When Something Is Wrong

| What you see | What to do |
|--------------|------------|
| "KubeiQ may not read ..." | [Update the role](connect-clusters.md#update-the-role), then scan again |
| An image "Could not be read from its registry" | The KubeiQ server cannot reach the registry, or the image is gone |
| "This server cannot isolate the check of Helm charts and Terraform" | The server's Linux is older than 5.13 or has Landlock turned off. Check plain YAML, or update the server |
| "The scanner stopped: the files need more time or memory than is allowed" | Upload fewer files at a time |
