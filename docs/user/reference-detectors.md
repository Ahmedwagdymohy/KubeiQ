# What Cluster Doctor Finds Without a Model

Cluster Doctor recognises the failures below with deterministic rules, with no AI model. The same
rules feed Watch, the Cluster Map, the Overview and the status bar, so a workload counted as
failing in one place is failing in all of them.

How to read the tables:

- **Root cause** is the line KubeiQ shows. Words in `<angle brackets>` here stand for names and
  values KubeiQ fills in from your cluster.
- **Fix offered** is the first command. In the app it is complete, with your real names. A
  placeholder remains only for a value KubeiQ cannot know (a password, a URL) and is named for
  what it holds, for example `<database-url>`.
- "Guidance" means KubeiQ names the cause and what to do, plus read-only commands to look
  further, but no single command can fix it.
- After a fix command, KubeiQ adds the commands that check the workload recovered, such as
  `kubectl rollout status`.

Every root cause has a **Show Evidence** fold with the log line, event or field it comes from, and
[**What Changed**](watch-and-alerts.md#what-changed) when a change came just before it.

You can add rules of your own, with no code, as a [detector pack](../detector-packs.md), and your
team's steps for any of these failures as a [runbook](runbooks.md).

Source: `backend/src/kubeiq/detectors/`. Each release must diagnose and fix the 18 workloads in
[`examples/broken-workloads`](../../examples/broken-workloads/README.md) with no model; that test
is the release gate.

## Containers

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| Crash loop, the log names a missing environment variable | `Environment variable <NAME> is missing` | `kubectl set env <workload> <NAME>=<placeholder> -c <container>`. When the variable is defined, or comes from `envFrom`, guidance to check the Secret or ConfigMap behind it |
| Crash loop, the API server answers Forbidden to the app | `ServiceAccount <name> is not allowed to <verb> <resource> in <namespace>` | `kubectl create role ... && kubectl create rolebinding ...` for that ServiceAccount (ClusterRole and binding for cluster-wide access), then a rollout restart. Checked with `kubectl auth can-i` |
| Crash loop, the app cannot resolve a Service name that does not exist | `Container '<name>' cannot resolve <host>: no Service named <host> in <namespace>` | `kubectl create service clusterip <host> --tcp=<port>:<port>` when the log shows the port; otherwise guidance |
| Crash loop, other DNS failures | `Hostname <host> cannot be resolved (DNS)` | Guidance: check the name, its Service and CoreDNS |
| Crash loop, image built for another architecture (`exec format error`) | `Image architecture does not match the node (amd64 vs arm64)` | Guidance: use a multi-arch image |
| Crash loop, a dependency rejects the credentials | `Database or dependency rejected the app's credentials` | Guidance: check the Secret the app uses |
| Crash loop, connection refused at startup | `A dependency refuses connections at startup` | Guidance: check the dependency and its Service endpoints |
| Crash loop, port already in use | `Port already in use inside the pod` | Guidance |
| Crash loop, permission denied or read-only file system | `Permission denied on a file or directory` | Guidance: check `securityContext` and volume permissions |
| Crash loop, a file is missing | `Expected file is missing in the container` | Guidance: check mounts, ConfigMap keys and the image |
| Crash loop, exit code 126, 127 or 139 with no log pattern | `Container command is not executable`, `Container command not found in the image`, `Process crashed (segmentation fault)` | Guidance |
| Crash loop with an error no rule knows | The line the app died on, quoted | When it is a configuration error and the container mounts a ConfigMap: `kubectl edit configmap <name>`, then a rollout restart. Otherwise guidance. A model, when configured, looks deeper |
| OOMKilled | `Memory limit <limit> is too low (container OOMKilled)` | `kubectl set resources <workload> -c <container> --limits=memory=<value>`: double the current limit, at least 256Mi. Without a limit: guidance |
| Image not found | `Image <image> not found in the registry (wrong tag or name)` | `kubectl set image <workload> <container>=<image>`, with the tag of a running image of the same repository when the cluster has one. Else the closest tag the registry has, as a suggestion, when [registry lookup](#registry-lookup) is on. Else `<existing-tag>` |
| Registry denies the pull | `Registry denied pulling <image> (missing or invalid pull secret)` | `kubectl create secret docker-registry regcred ...` with placeholders for the credentials, and the patch that adds it to the workload |
| Registry unreachable | `Node cannot reach the image registry` | Guidance: check node egress, proxy, DNS |
| Invalid image name | `Invalid image name: <image>` | `kubectl set image` as for a missing image |
| A Secret or ConfigMap key the pod needs is missing | `Secret <name> is missing key '<key>'` | `kubectl patch secret <name> --type merge -p ...` adding the key with a placeholder value, then a rollout restart |
| A Secret or ConfigMap the pod needs does not exist | `Secret <name> does not exist` | `kubectl create secret generic <name> --from-literal=<key>=<value>` (or `create configmap`), then a rollout restart |
| `runAsNonRoot` with an image that runs as root | `Image runs as root but runAsNonRoot is required` | Guidance: set `runAsUser` or use a non-root image |

A crashing init container is reported the same way, and the root cause says it blocks the app
containers.

## Probes

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| Probe points at a port the container does not listen on | `Readiness probe uses port <n>; container listens on <m>` | A `kubectl patch ... --type json` that sets the probe port, when the container declares exactly one port |
| Probe path answers 404 | `Readiness probe path <path> returns 404` | Guidance: use a health endpoint the app exposes |
| Nothing listens on the probe port | `Nothing listens on probe port <n>` | Guidance: check the listen port or raise `initialDelaySeconds` |
| Probe times out | `Readiness probe times out` | Guidance: raise `timeoutSeconds` or find why the endpoint is slow |

The same applies to liveness probes. A failing readiness probe is degraded; a failing liveness
probe is failing. A container that is ready now and failed its probe only while starting is not
reported.

## Scheduling and Capacity

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| Pod requests more CPU or memory than any node has free | `Pod requests <amount> cpu; no node has that free` | `kubectl set resources <workload> -c <container> --requests=cpu=<value>`, sized to fit the largest schedulable node |
| Other resources exhausted (GPU, ephemeral storage, pods) | `No node has enough free <resource> for this pod` | Guidance |
| Node selector or affinity matches no node | `No node matches the pod's nodeSelector or affinity` | Guidance |
| Untolerated taints | `Nodes have taints the pod does not tolerate` | Guidance |
| Nodes at their pod limit | `Nodes are at their maximum pod count` | Guidance |
| Pod evicted because its node ran low on memory or disk | `Node <node> ran low on memory and evicted the pod: container '<name>' used <used> with a request of <request>` | `kubectl set resources ... --requests=memory=<value>` from what the container used, and a command to delete the evicted pods |
| Node not ready | `The kubelet on this node is not reporting healthy` | Guidance: `kubectl describe node <node>` |
| Node under memory, disk or PID pressure, or with its network unavailable | `Node <node> is under <pressure>` | Guidance |

## Storage

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| Claim asks for a StorageClass that does not exist | `PersistentVolumeClaim <name> asks for StorageClass <class>, which does not exist` | A command that re-creates the claim with the cluster's default class (or its only class). `storageClassName` cannot be changed in place |
| Claim names no class and the cluster has no default | `PersistentVolumeClaim <name> names no StorageClass and the cluster has no default one` | `kubectl annotate storageclass <class> storageclass.kubernetes.io/is-default-class=true` when the cluster has exactly one class |
| Provisioner cannot create the volume | `The storage provisioner cannot create the volume: <its message>` | Guidance |
| The volume behind a claim is gone | `The volume behind PersistentVolumeClaim <name> no longer exists` | Guidance: restore from a backup or snapshot |
| Pod mounts a ConfigMap or Secret that does not exist | `ConfigMap <name> does not exist; the pod mounts it as a volume` | `kubectl create configmap <name> --from-file=<path-to-config-file>` (or `create secret generic`) |
| Pod mounts a claim that does not exist | `PersistentVolumeClaim <name> does not exist; the pod mounts it` | Guidance |
| Volume asks for a key the ConfigMap or Secret lacks | `The volume asks for key <key>, which the ConfigMap or Secret does not have` | Guidance |
| Volume still attached to another node | `The volume is still attached to another node; it allows one node at a time` | Guidance |

## Pods the API Server Refuses

These leave no pod to look at. KubeiQ reads the reason from the controller's events.

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| ResourceQuota exceeded | `ResourceQuota <name> allows <resource>=<limit> and <used> is in use; a new pod needs <n> more` | `kubectl patch resourcequota <name> --type merge -p ...` with the value that lets the missing pods in, then a command that makes the controller try again at once |
| Quota requires requests or limits the workload does not set | `ResourceQuota <name> requires every container to set <fields>; this workload does not` | `kubectl set resources <workload> ...` with placeholders for the values |
| LimitRange rejects the pod | `The namespace's LimitRange allows at most <max> <resource> per container; this one has a limit of <asked>` | `kubectl set resources <workload>` setting the value to the bound |
| ServiceAccount does not exist | `ServiceAccount <name> does not exist in <namespace>; the pods are set to run as it` | `kubectl create serviceaccount <name>`, then a command that makes the controller try again at once |
| Admission webhook cannot be called | `Admission webhook <name> must approve every new pod, and <why>; the API server refuses the pods` | A `kubectl patch` that sets the webhook's `failurePolicy` to `Ignore` until its backend is back, then a command that makes the controller try again at once. Needs the webhook rule of the read-only role |
| Admission webhook denies the pod | `Admission webhook <name> rejects the pod: <its message>` | `kubectl edit <workload>`, with the policy's message as guidance |
| Pod Security violation | `The namespace enforces the '<level>' Pod Security level and the pod breaks it: <what>` | `kubectl edit <workload>`, with the fields to set as guidance |

## Jobs and CronJobs

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| Job failed | The error line from the Job's log, quoted | A command that re-creates the Job from its own spec (needs `jq`), to run it again once the cause is fixed. For a Job of a CronJob, a command that starts it again from the CronJob as it is now, under the same name |
| Job stopped at its deadline | `Job <name> ran longer than its activeDeadlineSeconds (<n>s) and was stopped` | The same re-run command with `<deadline-seconds>` to fill in. For a Job of a CronJob, a `kubectl patch cronjob` that sets the deadline there, then the re-run |
| CronJob missed too many runs | `CronJob <name> missed more than 100 runs in a row and stopped scheduling` | `kubectl patch cronjob <name> --type merge -p '{"spec":{"startingDeadlineSeconds":300}}'` |
| CronJob schedule cannot be read | `CronJob <name> has a schedule Kubernetes cannot read: <schedule>` | `kubectl patch cronjob` with `<schedule>` to fill in |
| CronJob not starting its Jobs for another reason | The controller's event message, quoted | Guidance |

The re-run commands use `jq`.

## Services, Ingress and Certificates

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| Service selector matches no pods, and pods have a near-identical label | `Service selector app=<wrong> matches no pods (pods use app=<right>)` | `kubectl patch service <name> -p ...` with the label the pods use |
| Service whose workload is scaled to zero | `Deployment <name> is scaled to zero, so Service <name> has no pods` | `kubectl scale deployment/<name> --replicas=1`. Not reported while a sleep schedule holds the workload at zero |
| Service selector matches no pods | `Service selector <selector> matches no pods` | `kubectl edit service <name>` |
| Ingress routes to a Service that does not exist | `Ingress <name> routes to Service <service>, which does not exist (the namespace has Service <near>)` | A `kubectl patch ingress ... --type json` pointing at the near-named Service; without one, `kubectl edit ingress` |
| cert-manager certificate expired | `The certificate for <names> expired on <date>` | Guidance: fix what the issuer reports; cert-manager then renews it |
| cert-manager certificate expires within 14 days and was not renewed | `The certificate for <names> expires in <n> day(s) (<date>) and has not been renewed` | Guidance, with the issuer's message when renewal fails |
| cert-manager certificate not issued | `The certificate for <names> is not issued: <message>` | Guidance |

Certificate findings need cert-manager in the cluster and the cert-manager rule of the read-only
role. Expiry is read from the Certificate's status, never from the Secret.

## Autoscaling

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| HPA targets a workload that does not exist | `HorizontalPodAutoscaler <name> targets Deployment <target>, which does not exist (the namespace has Deployment <near>)` | `kubectl patch hpa <name> --type merge -p ...` pointing at the near-named workload; without one, guidance |
| HPA gets no metrics because pods set no request | `The pods set no cpu request, so the autoscaler cannot work out a usage percentage` | `kubectl set resources <workload> --requests=cpu=100m` (`memory=128Mi` for memory) |
| HPA gets no metrics because metrics-server is missing | `The cluster's resource metrics are not available: metrics-server is missing or not ready` | The `kubectl apply` that installs metrics-server |
| HPA asks for a custom metric nobody serves | `The metric the autoscaler asks for is not served: <message>` | Guidance: check the metrics adapter |
| HPA at its maximum | `Load asks for more than <max> replicas and the autoscaler may not add any` | `kubectl patch hpa <name> --type merge -p '{"spec":{"maxReplicas":<n>}}'`, raising the maximum by half |

## From Metrics

These run only when the cluster has a [metrics source](metrics.md). Each shows the query behind it.

| What KubeiQ sees | Root cause it reports | Fix it offers |
|---|---|---|
| A container with a CPU limit, throttled in a quarter or more of its CPU periods over 10 minutes | `CPU limit <limit> is too low: container '<name>' is throttled <n>% of the time` | `kubectl set resources <workload> -c <container> --limits=cpu=<value>`: double the current limit, at least 200m |
| 5xx answers at 5% or more, and at least three times what they were one minute before a rollout in the last hour (Istio or ingress-nginx counters) | `5xx answers rose from <n>% to <m>% after the rollout at <time> UTC` | `kubectl rollout undo <workload>`. Medium certainty: a model, when configured, looks further |
| OOMKilled, and memory climbed for 10 minutes or more before the kill | The OOMKilled cause above, with the climb as evidence | The same command, and the advice to look for a leak: a higher limit only delays it |

## Cluster DNS

| Failure | Root cause KubeiQ gives | Fix offered |
|---------|-------------------------|-------------|
| CoreDNS scaled to zero | `Cluster DNS is off: Deployment <name> is scaled to 0` | `kubectl scale deployment/<name> --replicas=2 -n kube-system` |
| CoreDNS pods not ready | Reported as cluster DNS down or degraded; the cause comes from the pod rules above | The fix for that cause |

## Symptoms and the Safety Net

- A stuck rollout, a workload with fewer ready replicas than desired, a Service whose matching
  pods are not ready, and a Job that reached its backoff limit are **symptoms**. KubeiQ groups
  them with the cause on the same workload into one issue and lists them as impact.
- **Nothing unhealthy is dropped.** A pod that no rule explains still becomes an issue, with
  what was seen and the commands to look further. With a model configured it goes to the
  model; without one it is reported as unexplained.

## Not Covered by Rules

CPU throttling and NetworkPolicy isolation have no rule in this version. A model, when
configured, can still investigate what the rules leave unexplained.

## Registry Lookup

When a tag does not exist and no workload in the cluster runs another tag of the same repository,
KubeiQ can ask the registry which tags there are. It is off until an admin turns it on in **Settings ›
Image Registries**, or with `KUBEIQ_REGISTRY_LOOKUP=true` in the server's environment.

- **What you get:** the closest existing tag in the fix command, and filled in under **Review Fix**. It is
  a suggestion: KubeiQ cannot know which version you meant. It stays with the same variant (`-alpine`,
  `-slim`) and the same major version. A different major version is mentioned, not put in the command.
- **What the registry learns:** the name of the image and the address KubeiQ asks from.
- **What KubeiQ does not do:** sign in, or read your pull secrets. Private repositories, registries inside
  your network and registries on another port than 443 have no answer, and the fix stays `<existing-tag>`.
- KubeiQ needs direct access to the internet for it. It does not go through an HTTP proxy.
