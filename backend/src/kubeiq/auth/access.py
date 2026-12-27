"""What a signed-in user may do and where, derived from project memberships (ADR 0036)."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal, get_args

# What a role is made of. Each one is checked on the server by at least one route or tool, and
# none of them is about KubeiQ itself: users, projects, roles and settings are for admins only.
Permission = Literal[
    "read",  # see clusters and what is in them
    "logs",  # read container logs, and what quotes them
    "investigate",  # Cluster Doctor, the assistant, security scans: runs them and reads results
    "notes",  # write in Team Memory
    "fix",  # apply and undo Cluster Doctor's fixes
    "edit",  # create and edit objects from YAML
    "scale",
    "restart",
    "jobs",  # trigger, suspend and resume CronJobs and Jobs
    "delete",
    "cordon",
    "drain",
    "files",  # list and download files in containers
    "exec",  # a terminal in containers
]
PERMISSIONS: frozenset[str] = frozenset(get_args(Permission))

# A permission that cannot be had without these, because it gives them anyway or is no use alone:
# investigations quote logs, YAML can set replicas, a terminal can print any file.
INCLUDES: dict[str, frozenset[str]] = {
    "read": frozenset(),
    "logs": frozenset({"read"}),
    "investigate": frozenset({"logs"}),
    "notes": frozenset({"investigate"}),
    "fix": frozenset({"investigate"}),
    "edit": frozenset({"scale", "restart", "jobs"}),
    "scale": frozenset({"read"}),
    "restart": frozenset({"read"}),
    "jobs": frozenset({"read"}),
    "delete": frozenset({"read"}),
    "cordon": frozenset({"read"}),
    "drain": frozenset({"cordon"}),
    "files": frozenset({"read"}),
    "exec": frozenset({"files"}),
}

# Viewers change nothing, and neither does a personal API token, whoever's it is (ADR 0018).
CHANGES_NOTHING: frozenset[str] = frozenset({"read", "logs", "investigate"})
BUILT_IN: dict[str, frozenset[str]] = {"viewer": CHANGES_NOTHING, "editor": PERMISSIONS}


def with_included(names: Iterable[str]) -> frozenset[str]:
    """These permissions and everything they include."""
    found: set[str] = set()
    todo = [n for n in names if n in PERMISSIONS]
    while todo:
        name = todo.pop()
        if name not in found:
            found.add(name)
            todo += INCLUDES[name]
    return frozenset(found)


def usable(stored: object) -> frozenset[str]:
    """What a stored list of permissions gives. A name this version does not know gives nothing,
    and one whose included permissions are missing does not count: never more than was saved."""
    if not isinstance(stored, list):
        return frozenset()
    known = {n for n in stored if isinstance(n, str) and n in PERMISSIONS}
    return frozenset(n for n in known if with_included([n]) <= known)


@dataclass(frozen=True)
class Grant:
    cluster_id: str
    namespaces: frozenset[str] | None  # None = every namespace and cluster-wide resources
    role: str  # "viewer", "editor", or the id of a custom role
    custom: frozenset[str] = frozenset()  # what that custom role gives

    @property
    def permissions(self) -> frozenset[str]:
        return BUILT_IN.get(self.role, self.custom)


@dataclass(frozen=True)
class Access:
    admin: bool = False
    grants: tuple[Grant, ...] = field(default_factory=tuple)
    # For admins: the clusters in any project. Admins may act on any cluster (to set projects
    # up), but lists show only these. None: no filter.
    in_projects: frozenset[str] | None = None
    # A personal API token: never a change, whatever the user may do in the app (ADR 0018).
    read_only: bool = False

    def can(self, permission: Permission, cluster_id: str, namespace: str | None) -> bool:
        """``namespace=None`` means all namespaces or a cluster-wide resource. Several grants add
        up, but each one only inside its own scope."""
        if permission not in PERMISSIONS:
            return False
        if self.read_only and permission not in CHANGES_NOTHING:
            return False
        if self.admin:
            return True
        return any(
            grant.namespaces is None or (namespace is not None and namespace in grant.namespaces)
            for grant in self._giving(permission)
            if grant.cluster_id == cluster_id
        )

    def _giving(self, permission: Permission) -> list[Grant]:
        return [g for g in self.grants if permission in g.permissions]

    def clusters(self, permission: Permission = "read") -> set[str] | None:
        """Clusters where the user has this permission at all; None means all."""
        if self.admin:
            return None if self.in_projects is None else set(self.in_projects)
        return {g.cluster_id for g in self._giving(permission)}

    def namespaces(self, cluster_id: str, permission: Permission = "read") -> set[str] | None:
        """Namespaces of a cluster where the user has this permission; None means all."""
        if self.admin:
            return None
        names: set[str] = set()
        for grant in self._giving(permission):
            if grant.cluster_id == cluster_id:
                if grant.namespaces is None:
                    return None
                names |= grant.namespaces
        return names
