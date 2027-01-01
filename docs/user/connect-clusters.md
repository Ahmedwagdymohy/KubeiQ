# Connect Clusters

KubeiQ reads a cluster through the Kubernetes API with credentials you give it. The recommended
way is one command that creates a read-only service account for KubeiQ in the cluster. KubeiQ
never gets your own credentials.

Open **Settings › Clusters** and choose **Add Cluster**. The dialog offers these methods:

| Method | Use it for |
|--------|------------|
| **Command** (Recommended) | Any cluster kubectl already reaches: GKE, EKS, AKS, minikube, kind, on-prem |
| **Kubeconfig** | When the machine with kubectl cannot reach KubeiQ over the network |
| **Token** | An API server address, a ServiceAccount token and its CA, entered by hand |
| **Cloud Identity** | GKE, EKS and AKS clusters, when KubeiQ runs in the same cloud. No key is stored |
| **Agent** | Private clusters KubeiQ cannot reach: an agent in the cluster connects out to KubeiQ. No credentials are stored |

Only admins can add clusters.

## The Connect Command

1. In **Add a Cluster**, choose **Command**.
2. Under **Where Does It Run?** pick the provider.
   - **GKE, EKS, AKS:** fill in the cluster's name and place, and the panel shows the provider's own
     command that gives kubectl access. Skip it if `kubectl get nodes` already works.
   - **minikube, kind:** check the **Cluster name**. It is filled with the default (`minikube` or
     `kind`); `minikube profile list` and `kind get clusters` show yours.
3. Under **Run This Command**, copy the command. It looks like this:

   ```bash
   curl -fsSL https://<your-kubeiq>/api/v1/connect.sh | sh -s -- --code <code>
   ```

   **Options** lets you set the **Name in KubeiQ**, the **kubectl context**, the **Project**, and
   whether to also allow the changes Cluster Manager offers.
4. Run it anywhere kubectl reaches the cluster: your laptop, Cloud Shell, a bastion or the KubeiQ
   server. The machine needs `kubectl` and `curl`, and must reach KubeiQ's address.
5. The panel moves to **Connected** by itself, and the cluster is in the project.

The code is valid for 15 minutes and connects one cluster. If the command fails, fix the cause
and run the same command again while the code is valid; after that choose **Get a New Command**.

### When the Command Stops

The command changes nothing until kubectl reaches the cluster, and the code stays valid.

| Message | What to do |
|---------|------------|
| `kubectl has no context named ...` | Copy the command it prints. It is the same one with a name kubectl knows; check that it is the cluster you want |
| `No kubectl context is selected` | The same: the printed command names one |
| `kubectl knows no cluster in this terminal` | Run it where `kubectl get nodes` works, for example another terminal or machine |
| `The cluster of context ... does not answer` | Read kubectl's reason below it, and start the cluster or the VPN |

### What the Command Does in the Cluster

- Creates the namespace `kubeiq` and the ServiceAccount `kubeiq` in it
- Applies the ClusterRole `kubeiq-readonly` and its binding
  ([`deploy/rbac/kubeiq-readonly.yaml`](../../deploy/rbac/kubeiq-readonly.yaml))
- Creates a token for that ServiceAccount (the Secret `kubeiq-token` in the `kubeiq` namespace)
- Sends a kubeconfig holding that token, the API server address and its CA to KubeiQ

KubeiQ tests the cluster before it saves anything: it must reach the API server and be allowed to
read. When the test fails, nothing is saved and the command prints why.

### Command Options

| Option | Effect |
|--------|--------|
| `--name NAME` | Cluster name in KubeiQ. Default: the context name, lowercased |
| `--context CONTEXT` | kubectl context to use. Default: the current one |
| `--server URL` | API server address KubeiQ should use, when it differs from the one in your kubeconfig |
| `--changes` | Also apply the changes role, see [Cluster Changes](cluster-changes.md) |
| `--google-identity EMAIL` | GKE: bind the read-only role to this Google service account, without a token |
| `--user USER` | AKS: bind it to this user, the object ID of KubeiQ's managed identity |
| `--group GROUP` | EKS: bind it to the group of an access entry |
| `--kubeiq URL` | KubeiQ's address, when the script was not downloaded from KubeiQ |
| `--remove` | Remove everything the script created in the cluster |

### Update the Role

A new version of KubeiQ may read more kinds of objects. The page that needs them names what is
missing, such as Istio or Gatekeeper, and everything else keeps working. Run the connect command again
to update the role; the token and the cluster in KubeiQ stay as they are.

### Remove Access

```bash
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh \
  | sh -s -- --remove --context <context>
```

This deletes the two ClusterRoles, their bindings and the `kubeiq` namespace. Then remove the
cluster in **Settings › Clusters**; removing it there changes nothing in the cluster.

## A Kubeconfig File

Use this when the machine with kubectl cannot reach KubeiQ.

1. Create a read-only kubeconfig where kubectl works. Without a code the script prints the file
   instead of sending it:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh \
     | sh -s -- --name prod > kubeiq-prod.yaml
   ```

2. In **Add a Cluster**, choose **Kubeconfig**. Enter a **Name** (lowercase letters, numbers and
   dashes, up to 40 characters), paste the file under **Kubeconfig** or choose it from your
   computer, and select **Add Cluster**.

The file is stored encrypted and is never shown again.

### What Is Refused in an Uploaded Kubeconfig

| In the file | Message | What to do |
|-------------|---------|------------|
| `exec` on a user (gcloud, aws, az and other login plugins) | `User ... logs in by running '...'. KubeiQ never runs commands from a kubeconfig` | Use the connect command, which creates a token instead |
| `auth-provider` on a user | `User ... uses an auth-provider plugin, which KubeiQ does not run` | Use the connect command |
| `client-certificate`, `client-key`, `tokenFile` or `token-file` on a user | `User ... points to a file` | Embed the data: `kubectl config view --minify --flatten --context=<context>` |
| `certificate-authority` on a cluster | `Cluster ... points to a CA file` | Embed it with the same `--flatten` command |

Why: the Kubernetes client runs `exec` and `auth-provider` plugins and reads the files a
kubeconfig names. For a file that comes from outside, that would be command execution and file
disclosure on the KubeiQ server. These fields are refused on upload and on connect, and they are
also removed every time a stored file is used, so a file saved by an older version cannot run
anything either.

A kubeconfig produced by `gcloud`, `aws` or `az` uses `exec`, so it is always refused. That is
expected: run the connect command against that cluster instead.

## The Server's Own Kubeconfig

The installer mounts `~/.kube` of the installing user into the API container, read-only. Its
contexts appear under **Settings › Clusters › Where clusters come from** as **Server
kubeconfig**. They cannot be removed there; hide the ones KubeiQ should not use.

In Docker, KubeiQ reaches API servers at `127.0.0.1` or `localhost` through
`host.docker.internal` (`KUBEIQ_KUBECONFIG_LOCALHOST_ALIAS`, set in `docker-compose.yml`), so a
local cluster that publishes its API server on the host works from this file.

## minikube and kind on the Same Machine

Local clusters that run in Docker sit on their own Docker network, which the KubeiQ containers
cannot reach by default.

- **minikube**: the installer joins KubeiQ to the `minikube` network when it exists. Start
  minikube first, or run the installer again afterwards.
- **Any local cluster**: run the connect command on that machine. When KubeiQ answers that it
  cannot reach the cluster, the command finds the Docker network the cluster runs on, connects
  KubeiQ's API container to it, and tries again. It records the network as `KUBEIQ_NETWORKS` in
  `~/kubeiq/.env`, so the link survives an update.

kind names its contexts `kind-<cluster>`. Pass `--context kind-<cluster>` when it is not the
current context.

If the link fails, the command prints the manual step:
`docker network connect <network> <backend-container>`.

## Clusters Through the Cloud Identity

When KubeiQ runs in Google Cloud, AWS or Azure, it can use the identity of the machine it runs on.
KubeiQ finds the clusters itself, stores no key, and signs in with short-lived tokens that it keeps
in memory only.

In **Add a Cluster**, choose **Cloud Identity**. It opens on the cloud KubeiQ runs in. **Check**
lists the clusters and shows the exact commands for anything missing, filled in for your account.
The sections below explain them. Run the commands where you are signed in to the cloud as an
administrator, not on the KubeiQ server.

KubeiQ looks for new clusters every five minutes. For a cluster that shows **No access**, choose
**Fix**, then **Check Access**.

### GKE

1. In **Cloud Identity**, choose **Google Cloud**.
2. **Your Project**: enter the **Project ID** that holds the GKE clusters.
3. **Service Account**: the panel shows the identity KubeiQ runs as. When it is the VM's default
   account, or there is none, it shows the `gcloud` commands that give the VM a dedicated
   account. Run them from Cloud Shell or your computer, not from the VM: the VM stops for a
   moment.
4. **Check Access**: select **Check**. It lists the project's clusters and, per cluster, the
   exact commands for anything missing. Two things are needed:
   - `roles/container.clusterViewer` on the project, so KubeiQ can list clusters
   - read access inside each cluster, granted with

     ```bash
     curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh \
       | sh -s -- --google-identity <service-account-email>
     ```

     This binds the read-only role to that Google identity instead of creating a token.
5. **Add the Project**: select **Add Project**. KubeiQ finds every cluster in it, and new ones
   as they appear.

### EKS

1. In **Cloud Identity**, choose **AWS**.
2. **Your Region**: enter the region of the EKS clusters. For clusters in another AWS account,
   select **The clusters are in another AWS account** and enter a role of that account.
3. **IAM Role**: the panel shows the role KubeiQ runs as, or the commands that give the EC2
   instance one. The instance keeps running.
4. **Check Access**: select **Check** and run the commands it shows.
5. Select **Add Region**.

KubeiQ needs two things. The first is permission to list clusters, on its role:

```bash
aws iam put-role-policy --role-name kubeiq --policy-name kubeiq-eks-list \
  --policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["eks:ListClusters","eks:DescribeCluster"],"Resource":"*"}]}'
```

The second is read access in each cluster, through an EKS access entry:

```bash
aws eks create-access-entry --cluster-name <cluster> --region <region> \
  --principal-arn arn:aws:iam::<account>:role/kubeiq
aws eks associate-access-policy --cluster-name <cluster> --region <region> \
  --principal-arn arn:aws:iam::<account>:role/kubeiq \
  --policy-arn arn:aws:eks::aws:cluster-access-policy/AmazonEKSViewPolicy \
  --access-scope type=cluster
```

A cluster that only uses the `aws-auth` ConfigMap needs access entries turned on first. The
ConfigMap keeps working, but AWS does not let you turn access entries off again:

```bash
aws eks update-cluster-config --name <cluster> --region <region> \
  --access-config authenticationMode=API_AND_CONFIG_MAP
```

**Where the role comes from.** KubeiQ uses the first it finds: a service account role (IRSA), an
ECS task role or EKS Pod Identity, then the EC2 instance role. It ignores AWS access keys in its
environment, which may be there for an AI model on Bedrock.

**KubeiQ in Docker on EC2.** The instance's metadata service must allow two network hops:

```bash
aws ec2 modify-instance-metadata-options --region <region> --instance-id <instance-id> \
  --http-endpoint enabled --http-put-response-hop-limit 2
```

**A role with a path.** AWS does not tell KubeiQ the path of an instance, task or Pod Identity
role. If yours has one, use the full ARN in the commands:
`aws iam get-role --role-name <role> --query Role.Arn --output text`.

**What the view policy leaves out.** `AmazonEKSViewPolicy` does not include Secrets, and also not
nodes, PersistentVolumes, StorageClasses, RBAC, custom resources or metrics. KubeiQ shows those as
not readable. To include everything but Secrets, use KubeiQ's own read-only role in place of the
policy: give the access entry a group, and bind the role to it.

```bash
aws eks create-access-entry --cluster-name <cluster> --region <region> \
  --principal-arn arn:aws:iam::<account>:role/kubeiq --kubernetes-groups kubeiq
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh \
  | sh -s -- --group kubeiq --context <context>
```

If the access entry exists already, use `update-access-entry` with the same options.

### AKS

1. In **Cloud Identity**, choose **Azure**.
2. **Your Subscription**: enter the **Subscription ID** that holds the AKS clusters.
3. **Managed Identity**: the panel shows the identity KubeiQ runs as, or the command that gives the
   VM one. When the VM has several, enter the **Client ID** of the one to use.
4. **Check Access**: select **Check** and run the commands it shows.
5. Select **Add Subscription**.

This works for clusters with **AKS-managed Microsoft Entra ID**. A cluster without it is listed as
not connected: turn Entra ID on for it, or use the connect command. KubeiQ never asks Azure for a
cluster's admin credentials.

KubeiQ needs two things. The first is permission to list clusters. The commands create a role that
can do only that:

```bash
az role definition create --role-definition '{"Name":"KubeiQ cluster list <subscription>","Description":"List AKS clusters, nothing else","Actions":["Microsoft.ContainerService/managedClusters/read"],"AssignableScopes":["/subscriptions/<subscription>"]}'
az role assignment create --assignee-object-id <principal-id> \
  --assignee-principal-type ServicePrincipal \
  --role 'KubeiQ cluster list <subscription>' --scope /subscriptions/<subscription>
```

The second is read access in each cluster. `<cluster-id>` is the cluster's resource ID:

```bash
az role assignment create --assignee-object-id <principal-id> \
  --assignee-principal-type ServicePrincipal \
  --role 'Azure Kubernetes Service Cluster User Role' --scope <cluster-id>
az role assignment create --assignee-object-id <principal-id> \
  --assignee-principal-type ServicePrincipal \
  --role 'Azure Kubernetes Service RBAC Reader' --scope <cluster-id>
```

The first of these lets KubeiQ read the cluster's address and CA. The second lets it read objects,
without Secrets, and works in clusters that use Azure RBAC. In a cluster with Kubernetes RBAC,
bind KubeiQ's read-only role instead of the second one:

```bash
az aks get-credentials --name <cluster> --resource-group <group> --subscription <subscription>
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh \
  | sh -s -- --user <principal-id>
```

A new role can take a few minutes to work in Azure. In AKS, KubeiQ can also use workload identity.

### Off the Cloud

On a machine without a cloud identity, the panel says so. Use the connect command instead: it works
for every cluster.

## Private Clusters Through the Agent

Use this when KubeiQ cannot reach the cluster's API server: a private GKE, EKS or AKS control plane,
a cluster behind a firewall or NAT, or one on a laptop. A small program, the KubeiQ Agent, runs in
the cluster and opens one connection **out** to KubeiQ. The cluster opens no port, and KubeiQ stores
no credentials for it.

**What it needs:** the cluster must reach KubeiQ's address, best over HTTPS. A proxy in front of
KubeiQ must allow WebSockets; the one KubeiQ installs does.

1. In **Add a Cluster**, choose **Agent**.
2. **Name the Cluster**, then select **Get Install Command**.
3. **Install the Agent**: check **KubeiQ address for the agent**. It must work from inside the cluster,
   so not `localhost`. Copy the command and run it where kubectl reaches the cluster, for example on
   the jump host:

   ```bash
   kubectl apply -f "https://<your-kubeiq>/api/v1/agent/install.yaml?code=<code>"
   ```

   The code works once, for an hour. Your kubectl user must be allowed to create ClusterRoles.
4. The panel moves to **Connected** by itself.

When the machine with kubectl cannot reach KubeiQ, open the address from the command on one that can,
save the file, and apply that file instead.

Everything works through the agent: Cluster Doctor, Cluster Map, Cluster Manager with logs and the
terminal, and Cluster Security.

**Access.** The agent uses its own ServiceAccount with the [read-only role](#the-read-only-role), so no
Secrets. Tick **Also allow the changes Cluster Manager offers** to add the changes role, see
[Cluster Changes](cluster-changes.md). To take the changes role away again, uninstall the agent and
install it without that option.

**Manage it** in **Settings › Clusters › Edit › Connection**: whether it is connected, when it was last
seen, and its version. **Revoke Agent** cuts it off at once. **New Install Command** installs it again,
on a new cluster, after a revoke, or to update the agent. An older agent keeps working after you update
KubeiQ; if it ever does not, the cluster shows **Needs an update**.

**Private certificate or outbound proxy.** The agent trusts public certificates. For KubeiQ behind your
own CA, mount the CA's PEM file in the agent's Deployment and set `KUBEIQ_CA_BUNDLE` to its path. For an
outbound proxy, set `HTTPS_PROXY` and `NO_PROXY` there.

**Uninstall.** Remove the cluster in KubeiQ, then remove the agent from the cluster. The two ClusterRoles
stay, because the connect command uses them too:

```bash
kubectl delete --ignore-not-found -f https://<your-kubeiq>/api/v1/agent/uninstall.yaml
```

How it works inside: [KubeiQ Agent](../agent.md).

## The Read-Only Role

[`deploy/rbac/kubeiq-readonly.yaml`](../../deploy/rbac/kubeiq-readonly.yaml) grants `get`, `list`
and `watch` on:

- Pods and pod logs, events, Services, endpoints and EndpointSlices, nodes, namespaces,
  ConfigMaps, PersistentVolumes and claims, ServiceAccounts, ResourceQuotas, LimitRanges
- Deployments, ReplicaSets, StatefulSets, DaemonSets, ControllerRevisions (their earlier versions),
  Jobs, CronJobs, HorizontalPodAutoscalers
- Ingresses, IngressClasses, NetworkPolicies, Gateway API gateways and routes
- StorageClasses, PodDisruptionBudgets, PriorityClasses, RBAC roles and bindings,
  CustomResourceDefinitions
- Admission webhook configurations and cert-manager Certificates, which Cluster Doctor uses to
  name a failing webhook and to read certificate expiry dates
- Node and pod metrics from metrics-server (`get`, `list`)

**Secrets are not in the role.** KubeiQ lists Secrets as metadata only (names, never values),
and with this role it cannot read them at all.

## The Optional Changes Role

[`deploy/rbac/kubeiq-changes.yaml`](../../deploy/rbac/kubeiq-changes.yaml) adds what Cluster
Manager's changes need. Apply it only where you turn changes on. See
[Cluster Changes](cluster-changes.md).

## Projects Hold Clusters

KubeiQ works with the clusters that are in a project. A connected cluster that is in no project
is listed in Settings as **Not in a project** and is not shown anywhere else, also not to admins.

- A cluster connected with a code joins the project the code was made for.
- With one project, a cluster added any other way joins that project.
- **Settings › Clusters › Edit › General** has the **Project** switch per cluster.

See [Users and Projects](users-and-projects.md).

## Plan Limits

The free plan includes 3 clusters, counted as distinct clusters across all projects. A fourth
cluster still connects, but stays outside the project, and the command says so:
`The Free plan includes 3 clusters, so it is not in project <name> yet`. Removing or hiding a
cluster frees its place. **Settings › License** shows the usage and the link to
**Join the Waitlist** for a larger plan.

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `This connect code is not valid or has expired` | Codes last 15 minutes and work once. Copy a new command from **Settings › Clusters** |
| `Cannot reach KubeiQ at ...` | The machine running the command cannot reach KubeiQ. Use the kubeconfig method, or pass `--kubeiq <url>` with an address that works from there |
| `KubeiQ cannot reach <server>` | KubeiQ's server cannot reach the API server address in your kubeconfig. Pass `--server` with an address it can reach, run KubeiQ where it has network access (VPN, private endpoint), or use the **Agent** |
| `... only works on this machine` | The API server is at `127.0.0.1`. Fine when KubeiQ runs on the same machine; otherwise pass `--server` |
| `KubeiQ reached <server>, but the cluster refused its access` | The role was not applied. Run the command again with a kubectl user that may create ClusterRoles |
| `No AWS identity found` or `No Azure identity found` | KubeiQ does not run in that cloud, or the machine has no role or identity. The panel shows the commands when it can |
| `The EC2 metadata service does not answer KubeiQ` | KubeiQ runs in a container and the instance allows one network hop. Run the command the panel shows |
| `The cluster does not let KubeiQ's IAM role read it` | The access entry or its view policy is missing. Choose **Fix**, then **Check Access** |
| `The cluster does not let KubeiQ's managed identity read it` | A role is missing in that cluster. Choose **Fix**, then **Check Access** |
| `It does not use Microsoft Entra ID` | Turn on Entra ID for the AKS cluster, or use the connect command |
| The agent stays at **Waiting for the agent** | Look at its log: `kubectl logs -n kubeiq-agent deploy/kubeiq-agent`. Usually the cluster cannot reach KubeiQ's address, or the code was used or has expired. [More causes](../agent.md#troubleshooting) |
| `The token was not issued` | The cluster's token controller did not fill the Secret within 30 seconds. Check the control plane |

For a cluster that worked and then stopped, see [Troubleshooting](troubleshooting.md).
