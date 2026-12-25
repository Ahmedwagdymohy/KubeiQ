"""Custom roles: admins make them from the core's permissions (ADR 0036).

What a role gives is decided in core (``kubeiq/auth``), where every request is checked. Making,
changing and handing out roles is what needs the license.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan, repository
from kubeiq.auth.access import Permission, usable, with_included
from kubeiq.auth.deps import AdminUser, require_admin
from kubeiq.auth.roles import CATALOGUE, FEATURE, RoleOut, ordered
from kubeiq.core.extensions import Extensions
from kubeiq.db.models import DEFAULT_ORG, CustomRole, GroupMembership, Project, ProjectMember
from kubeiq.db.session import get_session
from kubeiq_ee.sso import config as sso

MAX_ROLES = 50
TAKEN = {"admin", "editor", "viewer", "user", "owner"}  # would be taken for something they are not

router = APIRouter(prefix="/roles", tags=["users"], dependencies=[Depends(require_admin)])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _name(value: str) -> str:
    if value.lower() in TAKEN:
        raise ValueError(f"{value} means something else in KubeiQ. Choose another name")
    return value


class RoleIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: Annotated[
        str,
        Field(min_length=2, max_length=40, pattern=r"^[^\x00-\x1f\x7f]+$"),
        AfterValidator(_name),
    ]
    permissions: list[Permission] = Field(min_length=1, max_length=len(CATALOGUE))


def _need_license() -> None:
    if not plan.has_feature(FEATURE):
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            f"The {plan.plan_name()} plan does not include custom roles. {plan.upgrade_hint()}",
        )


def _labels(names: frozenset[str]) -> str:
    return ", ".join(p.label for p in CATALOGUE if p.id in names)


def _out(role: CustomRole) -> RoleOut:
    return RoleOut(
        id=role.id,
        name=role.name,
        built_in=False,
        permissions=ordered(usable(role.permissions)),
    )


async def _role(session: AsyncSession, role_id: str) -> CustomRole:
    role = await session.get(CustomRole, role_id)
    if role is None or role.org_id != DEFAULT_ORG:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Role not found")
    return role


async def _check_name(session: AsyncSession, name: str, role_id: str | None) -> None:
    same = select(CustomRole.id).where(
        CustomRole.org_id == DEFAULT_ORG, func.lower(CustomRole.name) == name.lower()
    )
    if any(found != role_id for found in await session.scalars(same)):
        raise _taken(name)


def _taken(name: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, f"There is already a role named {name}")


async def _save(session: AsyncSession, name: str) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise _taken(name) from exc


@router.post("", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
async def create_role(body: RoleIn, session: SessionDep, admin: AdminUser) -> RoleOut:
    _need_license()
    await _check_name(session, body.name, None)
    if len(await repository.custom_roles(session)) >= MAX_ROLES:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"There are {MAX_ROLES} roles, the most allowed"
        )
    gives = with_included(body.permissions)
    role = CustomRole(name=body.name, permissions=ordered(gives))
    session.add(role)
    await _save(session, body.name)
    await repository.record(
        session, admin.username, "role.create", target=role.name, detail=_labels(gives)
    )
    return _out(role)


@router.put("/{role_id}", response_model=RoleOut)
async def update_role(role_id: str, body: RoleIn, session: SessionDep, admin: AdminUser) -> RoleOut:
    """Everyone who has the role has the new permissions from their next request on."""
    _need_license()
    role = await _role(session, role_id)
    await _check_name(session, body.name, role.id)
    before, after, old_name = usable(role.permissions), with_included(body.permissions), role.name
    role.name, role.permissions = body.name, ordered(after)
    await _save(session, body.name)
    parts = [
        f"added {_labels(after - before)}" if after - before else "",
        f"removed {_labels(before - after)}" if before - after else "",
        f"was named {old_name}" if old_name != role.name else "",
    ]
    await repository.record(
        session,
        admin.username,
        "role.update",
        target=role.name,
        detail="; ".join(p for p in parts if p) or "no change",
    )
    return _out(role)


async def _used_by(session: AsyncSession, role_id: str) -> list[str]:
    """Where someone has the role, or would get it at their next sign-in."""
    found = []
    for model in (ProjectMember, GroupMembership):
        query = (
            select(Project.name)
            .join(model, model.project_id == Project.id)
            .where(model.role == role_id)
        )
        found += [f"project {name}" for name in await session.scalars(query.distinct())]
    for kind, model_of in sso.MODELS.items():
        if any(r.role == role_id for r in (await sso.load(session, model_of)).rules):
            found.append(f"the {sso.NAMES[kind]} groups")
    return sorted(set(found))


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(role_id: str, session: SessionDep, admin: AdminUser) -> None:
    """Works without a license. Refused while in use, so nobody loses access by surprise."""
    role = await _role(session, role_id)
    if used := await _used_by(session, role.id):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{role.name} is in use by {', '.join(used)}. Give those people another role first",
        )
    name = role.name
    await session.delete(role)
    await session.commit()
    await repository.record(session, admin.username, "role.delete", target=name)


def register(extensions: Extensions) -> None:
    extensions.routers.append(router)
