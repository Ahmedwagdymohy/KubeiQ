# Cluster Security

Finds what is exposed in a cluster and what to fix first. Trivy and Kubescape do the scanning; KubeiQ
gives them read-only access without Secrets, merges what they find and ranks it by risk.

## Scan a Cluster

1. Open **Cluster Security** and choose the cluster at the top.
2. Select **Scan cluster**. You need access to the whole cluster. The first scan downloads the scanners
   and Trivy's vulnerability database. Each download must match a checksum that is fixed in KubeiQ, and
   every result names the scanner and the version that reported it.
3. Read **Overview** first, then **Findings**. Kubernetes' own objects are hidden until you select
   **Show Kubernetes' own**.

If you can see only some namespaces, you see the results for those.

## Scan on a Schedule

As an admin, select **Schedule Scans** at the top of the page. Choose daily or weekly with an hour and a
time zone, or every few hours. It is off until you do, and set for each cluster.

- Clusters start within half an hour after the hour you chose, so they do not all scan together.
- If KubeiQ was off when a scan was due, it scans once when it is back.
- The line under the title says when the last scheduled scan ran, how it went, and when the next is. If a
  cluster could not be reached, it says so and tries again within the hour.

**What is kept:** the last 10 scans in full. From older ones, the last scan of each day stays for 90 days
with its score and counts only. Their findings and vulnerabilities are removed.

## Find Your Way

| Tab | Sections |
|-----|----------|
| Overview | The score, what to fix first and what changed |
| Risks | Findings, Vulnerabilities, Accepted |
| Compliance | Frameworks, Policies |
| Workloads | Network, Runtime, AI Workloads |
| Supply Chain | Images, Manifests |

Each section has its own address, such as `/security#vulnerabilities`, so you can share or bookmark it.
Runtime, AI Workloads, Policies, Images and Manifests need no scan. The others appear after the first one.

## See What Is New

**Since the Last Scan** on **Overview** shows what is new and what is fixed or gone. In **Findings** and
**Vulnerabilities**, select **Only new**.

Something is new only when the same scanner looked before and did not report it. So the first scan has
nothing new, and when a scanner was updated, failed or got new rules, the page says what it did not compare.

When a scan finds something new and critical, KubeiQ sends one message to your channels with the counts and
the first few. Vulnerabilities count when there is a fix. Turn it on or off under
[When to Alert](watch-and-alerts.md#when-to-alert).

## Fix These First

**Fix These First** on **Overview** lists the fixes that close the most, the best first. KubeiQ works it
out from the scan with rules, without an AI model.

- **Update the image ...** One rebuild or one newer tag closes every vulnerability in that image that has
  a fix. The line says how many, and names the packages that close the most.
- **A setting on several objects**, such as "Runs as root user: the same change on 12 objects". It is
  usually one change in a chart or a template.

Fixes that close critical results come first, then high ones. Kubernetes' own objects and what you
accepted are left out. Select a line to open the finding, or the image's vulnerabilities.

### Get It Once a Week

As an admin, select **Send Weekly** under the list. Choose the day, the hour and the time zone. It is off
until you do.

- Each cluster that was scanned in the last two weeks gets one message with its five best fixes.
- It goes to the channels that cluster's alerts go to. Quiet hours apply.
- The same switch is **Once a week, the five security fixes that close the most** under
  [When to Alert](watch-and-alerts.md#when-to-alert).

Turn on [scheduled scans](#scan-on-a-schedule) too, so that the digest is about this week.

## Accept a Risk

Some findings stay for a reason: a fix is planned, or something else already covers the risk. Accept them,
so that the list shows what is left to do.

1. Open a finding and select **Accept**. For a vulnerability, open its image under **Vulnerabilities** and
   select **Accept** on its line.
2. Choose where it holds:
   - a finding: this object. Admins can also choose every object in its namespace;
   - a vulnerability: wherever the image runs in the cluster, or one namespace.
3. Enter the reason. Others read it when they ask why it is still there.
4. Choose until when: 30, 90 or 180 days, or a date at most a year away.

You need the right to edit the object: its namespace, or the whole cluster for objects without a
namespace and for an image "wherever it runs". Accepting for every object in a namespace covers objects
created later too, so only admins can do that. Viewers and API tokens cannot accept. Accepting changes
nothing in the cluster, so it works with **Cluster Changes** off.

**What happens then**

- It leaves the open counts, **Highest risk**, **Fix These First**, the AI summary and the messages.
- Nothing is hidden. **Findings** and **Vulnerabilities** get an **Accepted** list, and the **Accepted** tab
  shows every acceptance with who made it, the reason, the date and how many results it covers.
- When the date passes, it is open again by itself. To end it sooner, select **End now**.
- It comes back before the date if it gets more severe than when you accepted it.
- An accepted vulnerability holds for the image in every version. The same CVE in another image is not
  accepted.
- The score does not change. It is the scanners' compliance score.
- Accepting and ending are recorded under **Settings › Activity**.

## Results From Scanners in the Cluster

If the cluster already runs one of these, KubeiQ reads what it found at each scan and puts it in the same
list. KubeiQ installs none of them.

| Tool | What is read |
|------|--------------|
| Trivy Operator | Vulnerability reports, configuration audits, RBAC and infrastructure assessments |
| Kyverno, and other tools that write policy reports | Failed and warned results of `PolicyReport` and `ClusterPolicyReport` |
| Kubescape operator | The configuration scan of each workload |

- The same problem on the same object from several scanners shows once, with all of them under **Reported
  by**. Each one shows its version, when the tool says it.
- The same CVE in the same image from Trivy and from Trivy Operator is one line, **Found by** both.
- Trivy Operator's exposed secret reports are not read: they quote what they found.
- Whoever may create report objects in a namespace chooses what they say. KubeiQ lets a report speak only
  about its own namespace, and never sends its words to the AI model. A report can add a finding, never
  hide one.
- Vulnerabilities that only a report in the cluster names are never marked **New**.

Clusters connected before this version need the role updated first:
[Update the role](connect-clusters.md#update-the-role).

## Network

**Network**, under **Workloads**, lists every workload and what limits its traffic, as of the last scan. The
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

## Loaded at Runtime

*Preview: new, and not yet tried against a real Kubescape node agent. It may still change.*

Most vulnerable packages in an image are never loaded by the workload. When a cluster runs the
Kubescape operator with its node agent, KubeiQ reads which packages each workload loads and marks
every vulnerability on **Vulnerabilities**:

| Mark | Meaning |
|------|---------|
| **Loaded** | A workload that runs the image loads the vulnerable package. These lead their severity |
| **Not loaded** | Kubescape has a finished, complete list for this image in every workload that runs it, and the package is on none. These come last |
| No mark | Not known. These keep the place their severity gives them |

"Not loaded" lowers a vulnerability, so KubeiQ says it only when it can:

- The node agent's profile of the workload says it is completed and complete. One that is still
  learning ("ready"), or that missed the start of a container ("partial"), does not count.
- The answer comes from the image's own list. A workload has one list per container; a sidecar
  without a list of its own stays not known, whatever the list of the main container says.
- The list is finished, no longer than KubeiQ reads (20,000 entries), and among the lists KubeiQ
  reads in one scan (400).

The line above the list says how many workloads have a list KubeiQ could not use.

The names and values KubeiQ reads from Kubescape (its labels, "completed", "complete") come from
Kubescape's source and documentation and have not been checked against a real install. If your
version writes them differently, everything stays not known, never wrongly "not loaded"; tell us
what you see.

The line above the list says how many are loaded, and **Only loaded at runtime** filters to them.
Severity is not changed: a critical that is not loaded is still shown as critical, lower down.

KubeiQ has no sensor of its own and does not install one. To add the node agent, open the hint
**Rank by what is loaded at runtime** on **Vulnerabilities** and run the Helm command it shows. It
installs an eBPF agent on every node, so read Kubescape's own documentation first. Results appear
after the agent's learning period, on the next scan.

A cluster connected before this version needs KubeiQ's read-only role applied again, or the scan
says that it may not read Kubescape's results:

```bash
kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-readonly.yaml
```

## Supply Chain

*Preview: new, and tried on a test cluster only. It may still change.*

**Images**, under **Supply Chain**, lists the images of the pods running now: how many pods use each, whether the
spec names it by digest or by a tag that can move, and the digest the node pulled. It needs no scan.

### Signatures

An image counts as signed only when someone you trust signed it. An admin adds the signers under
**Trusted signers**:

| Field | Meaning |
|-------|---------|
| Images | One repository (`ghcr.io/acme/web`), every repository under a folder (`ghcr.io/acme` or `ghcr.io/acme/`), a whole registry (`ghcr.io`), or `*` for every image. A folder ends at a `/`: `ghcr.io/acme` does not cover `ghcr.io/acme-other` |
| Public key | The contents of `cosign.pub`, for images signed with a key |
| Keyless identity | The identity and issuer in the certificate, for images signed in CI without a key |

**Verify signatures** then checks every running image with Cosign, against the digest that runs:

| Answer | Meaning |
|--------|---------|
| Signed by *name* | That signer's signature is valid for these bytes |
| Not signed | The image has no signature |
| Tag signed, not what runs | The tag has a valid signature in the registry, but the pod runs a different digest: the image was loaded onto the node (as kind does), or the tag has moved since the pod started |
| Signed by someone else | It has a signature, but not from a signer saved for its repository |
| No signer saved | Nobody is trusted for this repository, so nothing was checked |
| Could not be checked | The registry could not be read. Private registries need the logins under **Scan Private Images** |

KubeiQ reports this. It does not stop unsigned images from running: that takes an admission
policy (see [Policy Management](policy-management.md)).

### SBOM

**CycloneDX** and **SPDX** beside an image make its software bill of materials, read from the
image's registry at that moment, and download it. It can take minutes for a large image. Each
person can have one being made at a time, and KubeiQ makes two at a time in all; an API token
cannot ask for one.

### VEX

An image's maker can state that a vulnerability does not affect the image, in an
[OpenVEX](https://openvex.dev) file. An admin adds the file under **VEX documents**. On
**Vulnerabilities**, what a document settles is marked *Not affected (VEX)* or *Fixed (VEX)* and
moves to the end of the list. Nothing is removed, and every upload is in the activity log.

A statement counts only for the images it names, as an image reference or a package URL
(`pkg:oci/...`). A package URL needs its `repository_url`: `pkg:oci/nginx` alone does not say
whose nginx, and counts only for the image with the digest it carries. A product named another way (a CPE, a hash) is left out, and a document with a
statement that names no product is refused: a statement never comes to mean every image.

## AI Workloads

*Preview: new, and tried on a test cluster only. It may still change.*

**AI Workloads**, under **Workloads**, lists the agents, MCP servers, model servers and GPU workloads in the cluster,
and what each could reach. An agent acts on the text it reads, so what it can reach is what
someone who controls that text can reach. It needs no scan.

KubeiQ recognises a workload by its image, its name, the name of a model API key in its
environment, or a GPU. Variable values are never read. To mark one it missed, or to correct a
wrong guess, label the pod template:

```yaml
metadata:
  labels:
    kubeiq.io/ai-role: agent   # or mcp-server, model-server
```

Open a workload to see its checks, worst first:

| Check | Why it matters |
|-------|----------------|
| Its service account can do anything, read Secrets, or run commands in pods | A prompt that makes it call the Kubernetes API gets that access |
| It can reach any address | Nothing stops it from sending data out. KubeiQ writes a network policy to review |
| It runs privileged, shares the node's namespaces or mounts a folder of the node | It can leave its container |
| It may run as root | Code it is talked into running would be root |
| Secrets are in its environment | An agent made to print its environment gives them away |
| An MCP or model server can be reached from outside the cluster | These often have no sign-in of their own |

To stop new agents from getting these, open **Compliance › Policies**, choose a policy under **AI workloads**
and limit it to pods with the label `kubeiq.io/ai-role=agent`.

## Gatekeeper

With OPA Gatekeeper installed, **Compliance › Policies** lists its rules, what each does and how many
objects break it. The objects are in **Findings**, area **Policies**. Gatekeeper reports only the first
objects of each rule (20 unless you changed it), so the count can be higher than the list.

## Check the Nodes

kube-bench compares the files and settings of the nodes with the CIS Benchmark. It must run on the nodes, so
KubeiQ does not start it: you install it, and KubeiQ reads the result at the next scan.

1. Open **Compliance › Frameworks** and select **Install** under **Node Checks**. You need access to the whole cluster.
2. Look up the image's digest and enter the image with it, `docker.io/aquasec/kube-bench@sha256:...`:

   ```bash
   docker buildx imagetools inspect docker.io/aquasec/kube-bench:<version>
   ```

3. Select **Show Command** and run it with `kubectl` pointed at that cluster.
4. It runs every night at 01:17 in the cluster's time zone. The page also shows a command to run it now.
5. Scan the cluster again. The results are in **Compliance** as **CIS Nodes**, and in **Findings**, area
   **Nodes**.

**What it may see:** the node's processes, and read-only the folders of Kubernetes, the kubelet, systemd, the
network plugin and the node's programs. The node's keys are in there, and the Secrets mounted into its pods. That is why the pod
has no network (where your network plugin applies policies), no Kubernetes token and nothing it can write
to. etcd's data is left out, so the two checks about it are **Not checked**. Let only admins create pods in
the namespace `kubeiq-node-checks`.

- On GKE, EKS and AKS the provider runs the control plane. Its checks do not apply and are not counted.
- Results older than 3 days do not count.
- After you add nodes, run the install command again so that each one gets a pod. Do the same after a
  Kubernetes upgrade: the command names the version, which picks the edition of the benchmark.
- To use another namespace, set `KUBEIQ_NODE_CHECKS_NAMESPACE` on the KubeiQ server first.

To remove it: `kubectl delete namespace kubeiq-node-checks`.

## Runtime Alerts

Scans look at settings and images. Falco watches what containers do while they run, such as a shell opened
in a container. KubeiQ does not install Falco. If you run it, add it under
[Alert Intake](alert-intake.md#falco), and its alerts show under **Workloads › Runtime**.

- An alert says that something happened. It does not end by itself, and it is not part of the score.
- Open one to see what Falco said, the pod, the process and the user, and a link to the workload.
- Passwords in command lines are masked where KubeiQ recognizes them. Whoever ran the process chose its
  command line: do not run or open what it says.
- With the AI model turned on for the source, **What this may mean** says how soon to look and what to
  check. It cannot tell you that an alert is harmless.

You see alerts about the namespaces you may read. Alerts about a node need access to the whole cluster.

## Check Manifests

**Manifests**, under **Supply Chain**, checks files before they reach a cluster. It needs no scan and no cluster.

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
| "... entries were left out: they named no object, or one outside the namespace of their report" | A report in the cluster names an object KubeiQ does not accept from it. Nothing to do, unless you expected those results |
| An accepted finding is open again | Its date passed, someone ended it, or it got more severe. **Accepted** shows which |
| The weekly digest does not arrive | Add a channel under **Settings › Notifications**, and check that the cluster was scanned in the last two weeks |
| "Not scanned when it was due" | The reason follows. For a cluster that is down, KubeiQ tries again within the hour |
| "... was updated since the scan before, so its results are not compared" | Normal after an update. The next scan compares again |
| "kube-bench is installed ..., but its pod does not start" | `ErrImagePull` or `InvalidImageName`: the image or its digest is wrong. Run the install command again with the right one |
| The node checks' results "cannot be read" | Look at the pod's log with `kubectl logs -n kubeiq-node-checks -l app.kubernetes.io/name=kube-bench`. It should be one JSON document |
| An image "Could not be read from its registry" | The KubeiQ server cannot reach the registry, or the image is gone |
| "This server cannot isolate the check of Helm charts and Terraform" | The server's Linux is older than 5.13 or has Landlock turned off. Check plain YAML, or update the server |
| "The scanner stopped: the files need more time or memory than is allowed" | Upload fewer files at a time |
