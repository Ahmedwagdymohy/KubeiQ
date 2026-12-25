"""Commands that give the machine's cloud identity read access (ADR 0027).

Users copy them as they are, so every value is quoted for a shell. A value KubeiQ cannot know is a
named placeholder such as ``<instance-id>``, which the app highlights.
"""

import json
import re
import shlex
from typing import Any

EKS_VIEW_POLICY = "cluster-access-policy/AmazonEKSViewPolicy"
AKS_CLUSTER_USER = "Azure Kubernetes Service Cluster User Role"
AKS_READER = "Azure Kubernetes Service RBAC Reader"

_PLACEHOLDER = re.compile(r"<[a-z][a-z0-9-]*>")


def command(*words: str) -> str:
    """One shell command from its words, each quoted where a shell needs it."""
    return " ".join(w if _PLACEHOLDER.fullmatch(w) else shlex.quote(w) for w in words)


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


def _policy(action: str | list[str], resource: str) -> str:
    statement = {"Effect": "Allow", "Action": action, "Resource": resource}
    return _json({"Version": "2012-10-17", "Statement": [statement]})


def _trust(principal: dict[str, str]) -> str:
    statement = {"Effect": "Allow", "Principal": principal, "Action": "sts:AssumeRole"}
    return _json({"Version": "2012-10-17", "Statement": [statement]})


def role_name(role_arn: str) -> str:
    return role_arn.rsplit("/", 1)[-1]


# AWS


def instance_role(region: str, instance: str) -> list[str]:
    """Give an EC2 instance a role of its own, without any permission yet."""
    return [
        command(
            *("aws", "iam", "create-role", "--role-name", "kubeiq"),
            *("--assume-role-policy-document", _trust({"Service": "ec2.amazonaws.com"})),
        ),
        command("aws", "iam", "create-instance-profile", "--instance-profile-name", "kubeiq"),
        command(
            *("aws", "iam", "add-role-to-instance-profile"),
            *("--instance-profile-name", "kubeiq", "--role-name", "kubeiq"),
        ),
        command(
            *("aws", "ec2", "associate-iam-instance-profile", "--region", region),
            *("--instance-id", instance, "--iam-instance-profile", "Name=kubeiq"),
        ),
    ]


def metadata_hops(region: str, instance: str) -> str:
    """KubeiQ runs in a container: the metadata service's answer needs a second network hop."""
    return command(
        *("aws", "ec2", "modify-instance-metadata-options", "--region", region),
        *("--instance-id", instance, "--http-endpoint", "enabled"),
        *("--http-put-response-hop-limit", "2"),
    )


def eks_list(role_arn: str) -> list[str]:
    return [
        command(
            *("aws", "iam", "put-role-policy", "--role-name", role_name(role_arn)),
            *("--policy-name", "kubeiq-eks-list"),
            *("--policy-document", _policy(["eks:ListClusters", "eks:DescribeCluster"], "*")),
        )
    ]


def assume_role(machine_arn: str, role_arn: str) -> list[str]:
    """Let the machine's role assume another one, and the other one trust it."""
    account = role_arn.split(":")[4]
    return [
        command(
            *("aws", "iam", "create-role", "--role-name", role_name(role_arn)),
            *("--assume-role-policy-document", _trust({"AWS": machine_arn})),
        ),
        command(
            *("aws", "iam", "put-role-policy", "--role-name", role_name(machine_arn)),
            *("--policy-name", f"kubeiq-assume-{account}-{role_name(role_arn)}"[:128]),
            *("--policy-document", _policy("sts:AssumeRole", role_arn)),
        ),
    ]


def eks_read(cluster: str, region: str, role_arn: str, auth_mode: str | None) -> list[str]:
    """Read access in one cluster: an access entry with the view policy."""
    partition = role_arn.split(":")[1]
    where = ("--cluster-name", cluster, "--region", region)
    commands = []
    if auth_mode == "CONFIG_MAP":  # access entries are off in this cluster
        commands.append(
            command(
                *("aws", "eks", "update-cluster-config", "--name", cluster, "--region", region),
                *("--access-config", "authenticationMode=API_AND_CONFIG_MAP"),
            )
        )
    return [
        *commands,
        command("aws", "eks", "create-access-entry", *where, "--principal-arn", role_arn),
        command(
            *("aws", "eks", "associate-access-policy", *where, "--principal-arn", role_arn),
            *("--policy-arn", f"arn:{partition}:eks::aws:{EKS_VIEW_POLICY}"),
            *("--access-scope", "type=cluster"),
        ),
    ]


# Azure


def assign_identity(name: str, group: str, subscription: str, scale_set: bool) -> list[str]:
    kind = "vmss" if scale_set else "vm"
    return [
        command(
            *("az", kind, "identity", "assign", "--name", name),
            *("--resource-group", group, "--subscription", subscription),
        )
    ]


def _assign(principal: str, role: str, scope: str) -> str:
    return command(
        *("az", "role", "assignment", "create", "--assignee-object-id", principal),
        *("--assignee-principal-type", "ServicePrincipal", "--role", role, "--scope", scope),
    )


def aks_list(subscription: str, principal: str) -> list[str]:
    """A role that can only list clusters. The built-in ones that can either read every resource
    of the subscription or may fetch the credentials of every cluster in it."""
    scope = f"/subscriptions/{subscription}"
    name = f"KubeiQ cluster list {subscription}"
    role = {
        "Name": name,
        "Description": "List AKS clusters, nothing else",
        "Actions": ["Microsoft.ContainerService/managedClusters/read"],
        "AssignableScopes": [scope],
    }
    return [
        command("az", "role", "definition", "create", "--role-definition", _json(role)),
        _assign(principal, name, scope),
    ]


def aks_read(resource_id: str, principal: str, azure_rbac: bool, connect_url: str) -> list[str]:
    """Read access in one cluster: its address and CA, then its objects without Secrets."""
    user = _assign(principal, AKS_CLUSTER_USER, resource_id)
    if azure_rbac:
        return [user, _assign(principal, AKS_READER, resource_id)]
    # Entra ID signs in, but permissions are Kubernetes RBAC: bind KubeiQ's read-only role.
    _, _, subscription, _, group, *_, name = resource_id.split("/")
    return [
        user,
        command(
            *("az", "aks", "get-credentials", "--name", name),
            *("--resource-group", group, "--subscription", subscription),
        ),
        " | ".join(
            [
                command("curl", "-fsSL", connect_url),
                command("sh", "-s", "--", "--user", principal),
            ]
        ),
    ]
