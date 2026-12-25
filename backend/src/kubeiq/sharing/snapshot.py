"""The copy of a report that may leave KubeiQ.

Readers of a link are strangers. The copy starts from the report its creator can see, keeps only
the fields named in ``SharedReport``, and then every text in it loses addresses and names. What a
workload is called, what it logged and which image it runs stays: without that it says nothing.
"""

import ipaddress
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from kubeiq.agent.diagnosis import DiagnosisReport
from kubeiq.investigations.report import IncidentReport, IssueReport
from kubeiq.sharing.models import SharedReport

MAX_ISSUES = 50
MAX_ITEMS = 100  # affected resources, impact lines
MAX_TEXT = 4000

ADDRESS = "[address]"
NAME = "[name]"

_IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?![\w]|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])((?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4})(?![\w:.])")
_NODE_IP = re.compile(r"\bip-\d{1,3}(?:-\d{1,3}){3}\b")
_API_SERVERS = re.compile(
    r"(?i)(?<![\w.-])[\w.-]+\.(?:eks\.amazonaws\.com(?:\.cn)?|azmk8s\.io|gke\.goog)(?![\w-])"
)
_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
# As the API server refuses people: User "jane" cannot list pods.
_USER = re.compile(r"""(?i)\b(user\s*[:=]?\s*\\?["'])(?!system:)([^"'\\]+)(\\?["'])""")


def _ipv4(match: re.Match[str]) -> str:
    try:
        address = ipaddress.ip_address(match[1])
    except ValueError:
        return match[0]
    # "app:1.2.3.4" is an image and its version. An internal address after a colon is one.
    after_colon = re.search(r"\w:$", match.string[: match.start()]) is not None
    return match[0] if after_colon and address.is_global else ADDRESS


def _ipv6(match: re.Match[str]) -> str:
    try:
        ipaddress.ip_address(match[1])
    except ValueError:
        return match[0]  # a time, for example
    return ADDRESS


def scrub(text: str, server: str | None = None) -> str:
    """Without IP addresses, the cluster's API server, e-mail addresses and user names."""
    host = urlsplit(server).hostname if server else None
    if host:
        text = re.sub(rf"(?i)(?<![\w.-]){re.escape(host)}(?![\w-])", ADDRESS, text)
    text = _API_SERVERS.sub(ADDRESS, text)
    text = _NODE_IP.sub(f"ip-{ADDRESS}", text)
    text = _IPV6.sub(_ipv6, _IPV4.sub(_ipv4, text))
    text = _USER.sub(rf"\g<1>{NAME}\g<3>", text)
    return _EMAIL.sub(NAME, text)


def cluster_name(name: str) -> str:
    """The cluster's own name. Contexts put a cloud account, a project or a user before it:
    ``arn:aws:eks:...:cluster/prod``, ``gke_project_zone_prod``, ``jane@prod``."""
    name = name.rsplit("/", 1)[-1].rsplit("@", 1)[-1]
    parts = name.split("_", 3)
    return parts[3] if len(parts) == 4 and parts[0] == "gke" else name


def namespace_of(ref: str) -> str | None:
    parts = ref.split("/")
    return parts[1] if len(parts) >= 3 else None


def readable_part(
    found: DiagnosisReport, may_read: Callable[[str | None], bool]
) -> DiagnosisReport:
    """Without the issues of namespaces the creator may not see."""
    kept = [d for d in found.diagnoses if may_read(namespace_of(d.workload))]
    return found.model_copy(update={"diagnoses": kept})


def _clean(value: Any, server: str | None) -> Any:
    if isinstance(value, str):
        return scrub(value, server)[:MAX_TEXT]
    if isinstance(value, list):
        return [_clean(item, server) for item in value[:MAX_ITEMS]]
    if isinstance(value, dict):
        return {key: _clean(item, server) for key, item in value.items()}
    return value


def _issue(issue: IssueReport, may_read: Callable[[str | None], bool]) -> dict[str, Any]:
    fields = issue.model_dump(mode="json")
    fields["affected"] = [ref for ref in issue.affected if may_read(namespace_of(ref))]
    fields["evidence"] = [
        item.model_dump(mode="json") for item in issue.evidence if may_read(namespace_of(item.ref))
    ]
    return fields


def take(
    report: IncidentReport, may_read: Callable[[str | None], bool], server: str | None
) -> SharedReport:
    fields = report.model_dump(mode="json", exclude={"issues"})
    fields["issues"] = [_issue(i, may_read) for i in report.issues[:MAX_ISSUES]]
    copy = SharedReport.model_validate(_clean(fields, server))
    copy.left_out = max(0, len(report.issues) - MAX_ISSUES)
    return copy
