"""Projects (admins only): which clusters and namespaces each member can use."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan, repository, roles
from kubeiq.auth.deps import AdminUser
from kubeiq.auth.models import MemberOut, ProjectIn, ProjectOut, Scope
from kubeiq.db.models import GroupMembership, Project, User
from kubeiq.db.session import get_session

router = APIRouter(prefix="/projects", tags=["projects"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _out(session: AsyncSession, project: Project) -> ProjectOut:
    members = [
        MemberOut(user_id=u.id, username=u.username, role=m.role)
        for m, u in await repository.project_members(session, project.id)
    ]
    return ProjectOut(
        id=project.id,
        name=project.name,
        description=project.description,
        scopes=[Scope.model_validate(s) for s in repository.scopes_of(project)],
        members=members,
        group_members=[
            MemberOut(user_id=u.id, username=u.username, role=m.role)
            for m, u in await repository.group_members(session, project.id)
        ],
        created_at=project.created_at,
    )


def _limit(message: str) -> HTTPException:
    # 402 like the user limit: the fix is a bigger plan, not a permission.
    return HTTPException(
        status.HTTP_402_PAYMENT_REQUIRED,
        f"The {plan.plan_name()} plan allows {message}. {plan.upgrade_hint()}",
    )


async def _check_clusters(session: AsyncSession, project: Project, body: ProjectIn) -> None:
    """Over the limit, existing clusters keep working; only adding more is refused."""
    others = [p for p in await repository.list_projects(session) if p.id != project.id]
    before = repository.clusters_of([*others, project])
    after = repository.clusters_of(others) | {s.cluster_id for s in body.scopes}
    most = plan.max_clusters()
    if most is not None and len(after) > most and len(after) > len(before):
        raise _limit(f"up to {most} clusters across projects")


async def _check_members(session: AsyncSession, before: dict[str, str], body: ProjectIn) -> None:
    """Whoever has a custom role keeps it, also after a license ended; giving one needs it."""
    for member in body.members:
        if await session.get(User, member.user_id) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown project member")
        if before.get(member.user_id) != member.role:
            await roles.check_given(session, member.role)


async def _members_changed(
    session: AsyncSession, before: dict[str, str], after: dict[str, str]
) -> str | None:
    """For the activity log: who got, changed or lost a role."""
    known = await roles.names(session)
    people = {u.id: u.username for u in await repository.list_users(session)}
    parts = []
    for user_id in sorted(before.keys() | after.keys(), key=lambda u: people.get(u, "")):
        old, new = before.get(user_id), after.get(user_id)
        if old == new:
            continue
        text = f"{people.get(user_id, 'removed user')}: "
        text += roles.name_of(new, known) if new else "no access"
        parts.append(text + (f" (was {roles.name_of(old, known)})" if old else ""))
    return "Members: " + ", ".join(parts) if parts else None


async def _save(session: AsyncSession, project: Project, body: ProjectIn) -> str | None:
    """Returns what changed about the members, for the activity log."""
    await _check_clusters(session, project, body)
    before = (
        {m.user_id: m.role for m, _ in await repository.project_members(session, project.id)}
        if project.id
        else {}
    )
    await _check_members(session, before, body)
    session.add(project)
    project.name = body.name.strip()
    project.description = body.description
    project.scopes = [
        {
            "cluster_id": s.cluster_id,
            "namespaces": sorted({n.strip() for n in s.namespaces if n.strip()}),
        }
        for s in body.scopes
    ]
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Project {body.name} already exists"
        ) from exc
    after = {m.user_id: m.role for m in body.members}
    await repository.set_members(session, project.id, list(after.items()))
    return await _members_changed(session, before, after)


@router.get("", response_model=list[ProjectOut])
async def list_projects(admin: AdminUser, session: SessionDep) -> list[ProjectOut]:
    return [await _out(session, p) for p in await repository.list_projects(session)]


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(body: ProjectIn, admin: AdminUser, session: SessionDep) -> ProjectOut:
    most = plan.max_projects()
    if plan.reached(len(await repository.list_projects(session)), most):
        raise _limit(f"{most} project" + ("" if most == 1 else "s"))
    project = Project()
    detail = await _save(session, project, body)
    await repository.record(
        session, admin.username, "project.create", target=project.name, detail=detail
    )
    return await _out(session, project)


@router.put("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: str, body: ProjectIn, admin: AdminUser, session: SessionDep
) -> ProjectOut:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    detail = await _save(session, project, body)
    await repository.record(
        session, admin.username, "project.update", target=project.name, detail=detail
    )
    return await _out(session, project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: str, admin: AdminUser, session: SessionDep) -> None:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    name = project.name
    await repository.set_members(session, project.id, [])
    await session.execute(delete(GroupMembership).where(GroupMembership.project_id == project.id))
    await session.delete(project)
    await session.commit()
    await repository.record(session, admin.username, "project.delete", target=name)
