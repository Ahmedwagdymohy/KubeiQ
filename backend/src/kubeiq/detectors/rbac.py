"""An app the API server answers with Forbidden: its service account lacks a permission."""

import re

from kubeiq.detectors.commands import target
from kubeiq.detectors.models import Finding

_FORBIDDEN = re.compile(
    r'is forbidden: User "system:serviceaccount:(?P<sa_namespace>[\w.-]+):(?P<account>[\w.-]+)" '
    r'cannot (?P<verb>\w+) resource "(?P<resource>[\w./-]+)"'
    r'(?: in API group "(?P<group>[\w.-]*)")?'
    r'(?: in the namespace "(?P<namespace>[\w.-]+)"| at the cluster scope)?'
)
_READ = {"get", "list", "watch"}


def refine_forbidden(finding: Finding, line: str, namespace_of_pod: str | None = None) -> None:
    """Name the missing permission and build the Role and RoleBinding that grant it."""
    found = _FORBIDDEN.search(line)
    if not found:
        return
    account, sa_namespace = found["account"], found["sa_namespace"]
    verb, resource, group = found["verb"], found["resource"], found["group"] or ""
    namespace = found["namespace"]
    what = f"{resource}.{group}" if group else resource
    where = f"in {namespace}" if namespace else "across the cluster"
    finding.cause = f"ServiceAccount {account} is not allowed to {verb} {what} {where}"
    # An app that lists usually also gets and watches; one grant for reading saves a second crash.
    verbs = "get,list,watch" if verb in _READ else verb
    name = f"{account}-{resource.split('/')[0]}-{'reader' if verb in _READ else verb}"
    subject = f"--serviceaccount={sa_namespace}:{account}"
    if namespace:
        finding.fix = f"Grant {account} {verbs.replace(',', ', ')} on {what} in {namespace}"
        command = (
            f"kubectl create role {name} --verb={verbs} --resource={what} -n {namespace} && "
            f"kubectl create rolebinding {name} --role={name} {subject} -n {namespace}"
        )
        finding.verify = [
            f"kubectl auth can-i {verb} {what} -n {namespace} "
            f"--as=system:serviceaccount:{sa_namespace}:{account}"
        ]
    else:
        finding.fix = f"Grant {account} {verbs.replace(',', ', ')} on {what} cluster-wide"
        command = (
            f"kubectl create clusterrole {name} --verb={verbs} --resource={what} && "
            f"kubectl create clusterrolebinding {name} --clusterrole={name} {subject}"
        )
        finding.verify = [
            f"kubectl auth can-i {verb} {what} --as=system:serviceaccount:{sa_namespace}:{account}"
        ]
    finding.commands.insert(0, command)
    workload = finding.workload or ""
    if namespace_of_pod and workload.split("/")[0] in {"Deployment", "StatefulSet", "DaemonSet"}:
        # The crash loop tries again on its own, up to five minutes later; a restart goes now.
        finding.commands.insert(
            1, f"kubectl rollout restart {target(workload)} -n {namespace_of_pod}"
        )
    finding.details.update(service_account=account, verb=verb, resource=what)
