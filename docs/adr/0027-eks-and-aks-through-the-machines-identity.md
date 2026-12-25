# 0027 — EKS and AKS through the machine's identity

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0003 (`ClusterSource`), ADR 0011 (cloud identity, GKE first)

## Context
On a Google Cloud VM, KubeiQ finds GKE clusters with the VM's identity and stores nothing. EKS and
AKS clusters needed the connect command, one by one, and a stored ServiceAccount token each. ADR
0011 left them to follow the GKE pattern.

## Decision
Two more sources, `clusters/eks.py` and `clusters/aks.py`, on a shared base (`clusters/cloud.py`).
An admin names a region or a subscription; KubeiQ lists its clusters every five minutes.

**AWS** (`clusters/aws.py`, `clusters/sigv4.py`)
- The identity is the first of: a web identity token (IRSA), the container credentials endpoint
  (ECS task role, EKS Pod Identity), the EC2 instance role over IMDSv2. A region may name a role
  to assume, for clusters in another account.
- Long-lived keys in the environment or in files are ignored on purpose. They are often there for
  an AI model on Bedrock, and are not the machine's identity.
- The cluster token is a presigned STS `GetCallerIdentity` request that names the cluster in a
  signed header. Read access is an EKS access entry with `AmazonEKSViewPolicy`, which has no
  Secrets. It also has no nodes, volumes, RBAC, custom resources or metrics: KubeiQ shows those as
  not readable. `AmazonEKSAdminViewPolicy` reads Secrets, so KubeiQ never suggests it. For the full
  read-only role, an access entry can carry a group that `connect.sh --group` binds.

**Azure** (`clusters/azure.py`)
- The identity is workload identity when the pod has it, else the VM's managed identity.
- The cluster token is a Microsoft Entra token for the AKS server application, which exists only
  for clusters with AKS-managed Entra ID. Others are listed with the reason and not connected.
- Azure returns a cluster's CA only inside `listClusterUserCredential`. KubeiQ calls it only for
  clusters with managed Entra ID, keeps the CA and drops the rest. It never calls
  `listClusterAdminCredential`.
- Listing uses a custom role with one action, `managedClusters/read`. The built-in Reader reads the
  whole subscription, and Cluster User on a subscription could fetch credentials of clusters
  without Entra ID. Per cluster: Cluster User, plus RBAC Reader with Azure RBAC, or
  `connect.sh --user` with Kubernetes RBAC.

**Both**
- Tokens live in memory, are renewed before they end, and are not logged.
- Metadata addresses are constants. Regions, subscriptions, roles and names are validated before
  they reach a URL. Requests go to the clouds' own hosts (public, government and China) and to the
  endpoint the cloud returned, without redirects, with the cluster's CA always checked.
- When a cloud does not answer, known clusters stay and the region or subscription shows the error.
- Admins only; every change is audited. Regions and subscriptions are settings, so there is no
  migration.

**No new dependency.** botocore is installed only because LiteLLM brings it, and azure-identity is
not installed. botocore would also read config files, run `credential_process` and follow
`AWS_ENDPOINT_URL`, which this feature must not do. What is needed is one signature and a few HTTPS
calls through `requests`. The signer is tested against AWS's published vectors and against botocore.

## Consequences
- The three clouds share one section in Settings and on /welcome: **Cloud Identity**.
- In Docker on EC2 the metadata service needs a hop limit of 2; KubeiQ says so with the command.
- AWS leaves a role's path out of a session's name, so for a role with a path the ARN in the
  commands must be corrected by hand. The user docs say how.
- Turning on access entries for a cluster that only uses `aws-auth` cannot be undone in AWS.
- KubeiQ owns a small signer. If it needs more AWS APIs than these, reconsider botocore.
- This was built against fakes of the documented APIs and has not yet run in a real AWS or Azure
  account.
