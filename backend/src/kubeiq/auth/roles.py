"""Project roles: the built-in Viewer and Editor, and custom ones (ADR 0036).

The commercial package makes and changes custom roles. What a role gives is decided here, so it
holds in every plan, also after a license ended or without ``ee/``.
"""

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan, repository
from kubeiq.auth.access import BUILT_IN, INCLUDES, Permission, usable, with_included

FEATURE = "custom-roles"  # the license feature (ee/tools/license_tool.py)
BUILT_IN_NAMES = {"viewer": "Viewer", "editor": "Editor"}


class PermissionOut(BaseModel):
    id: Permission
    label: str
    text: str
    group: str
    includes: list[str]  # everything that comes with it


class RoleOut(BaseModel):
    id: str
    name: str
    built_in: bool
    permissions: list[str]


class RolesOut(BaseModel):
    roles: list[RoleOut]
    permissions: list[PermissionOut]  # everything a role can be made of
    can_manage: bool  # whether the plan includes making roles and giving them to more people


_CATALOGUE: list[tuple[str, list[tuple[Permission, str, str]]]] = [
    (
        "Look",
        [
            ("read", "View", "Clusters, workloads, events, the map and security results"),
            ("logs", "Read logs", "Container logs"),
            (
                "investigate",
                "Investigate",
                "Cluster Doctor, incidents, reports, the assistant and security scans",
            ),
        ],
    ),
    (
        "Workloads",
        [
            ("restart", "Restart", "Restart Deployments, StatefulSets and DaemonSets"),
            ("scale", "Scale", "Change the number of replicas"),
            ("jobs", "Run jobs", "Trigger, suspend and resume CronJobs and Jobs"),
            ("fix", "Apply fixes", "Apply and undo the fixes Cluster Doctor offers"),
            (
                "edit",
                "Edit YAML",
                "Create and edit any object except Secrets. This can start containers of any kind",
            ),
            ("delete", "Delete", "Delete any object"),
        ],
    ),
    (
        "Containers",
        [
            ("files", "Browse files", "List and download files. They can hold secrets"),
            ("exec", "Open a terminal", "Run any command in a container"),
        ],
    ),
    (
        "Nodes",
        [
            ("cordon", "Cordon", "Stop and allow new pods on a node. Needs the whole cluster"),
            ("drain", "Drain", "Move all pods off a node. Needs the whole cluster"),
        ],
    ),
    ("Team", [("notes", "Write notes", "Notes in Team Memory on how incidents ended")]),
]
CATALOGUE = [
    PermissionOut(
        id=id, label=label, text=text, group=group, includes=sorted(with_included(INCLUDES[id]))
    )
    for group, entries in _CATALOGUE
    for id, label, text in entries
]


def ordered(names: frozenset[str]) -> list[str]:
    return [p.id for p in CATALOGUE if p.id in names]


async def all_roles(session: AsyncSession) -> list[RoleOut]:
    built_in = [
        RoleOut(id=id, name=name, built_in=True, permissions=ordered(BUILT_IN[id]))
        for id, name in BUILT_IN_NAMES.items()
    ]
    custom = [
        RoleOut(id=r.id, name=r.name, built_in=False, permissions=ordered(usable(r.permissions)))
        for r in await repository.custom_roles(session)
    ]
    return built_in + custom


async def names(session: AsyncSession) -> dict[str, str]:
    return {r.id: r.name for r in await all_roles(session)}


def name_of(role: str, known: dict[str, str]) -> str:
    return known.get(role, "Removed role")


async def check_given(session: AsyncSession, role: str) -> None:
    """Raise unless an admin may give this role to one more person or group."""
    if role in BUILT_IN:
        return
    if role not in {r.id for r in await repository.custom_roles(session)}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "This role does not exist")
    if not plan.has_feature(FEATURE):
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            f"The {plan.plan_name()} plan does not include custom roles. {plan.upgrade_hint()}",
        )
