"""Settings, Sign-In: the company's identity providers (admins only)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.v1.connect import base_url
from kubeiq.auth import plan, plans, repository, roles
from kubeiq.auth.access import BUILT_IN
from kubeiq.auth.deps import AdminUser, require_admin
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import accounts as core_accounts
from kubeiq.auth.oidc import outbound, protocol
from kubeiq.auth.oidc.config import InvalidError, parse
from kubeiq.db.session import get_session
from kubeiq_ee.sso import accounts, config, directory, saml
from kubeiq_ee.sso.config import MODELS, NAMES, Kind, Ldap, Oidc, Provider, Saml

router = APIRouter(prefix="/settings/sso", tags=["settings"], dependencies=[Depends(require_admin)])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class SsoOut(BaseModel):
    licensed: bool
    providers: dict[Kind, dict[str, Any]]


class TestIn(BaseModel):
    settings: dict[str, Any]
    username: str | None = Field(default=None, max_length=254)  # LDAP: someone to look up


class TestOut(BaseModel):
    ok: bool
    message: str
    member_of: list[str] = Field(default_factory=list)  # groups to choose from


async def _view(session: AsyncSession, request: Request) -> SsoOut:
    address = base_url(request)
    return SsoOut(
        licensed=plan.has_feature(config.FEATURE),
        providers={
            kind: config.view(await config.load(session, model), address)
            for kind, model in MODELS.items()
        },
    )


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, message)


def _parse(kind: Kind, values: dict[str, Any]) -> Provider:
    try:
        return parse(MODELS[kind], values)
    except InvalidError as exc:
        raise _unprocessable(str(exc)) from None


def _need_license() -> None:
    if not plan.has_feature(config.FEATURE):
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            f"{plans.needs(config.FEATURE, 'Company sign-in')}. {plan.upgrade_hint()}",
        )


async def _check_rules(session: AsyncSession, provider: Provider, saved: Provider) -> None:
    for rule in provider.rules:
        if rule.role != "admin" and rule not in saved.rules:
            await roles.check_given(session, rule.role)
    known = {p.id for p in await repository.list_projects(session)}
    if any(r.project_id and r.project_id not in known for r in provider.rules):
        raise _unprocessable("A group points to a project that does not exist any more")


def _role_name(role: str, known: dict[str, str]) -> str:
    return role if role in {"admin", *BUILT_IN} else roles.name_of(role, known)


async def _changes(session: AsyncSession, old: Provider, new: Provider) -> str:
    """For the activity log: what is different, and who the rules let in. No secret values."""
    fields = [
        name.replace("_", " ")
        for name in type(new).model_fields
        if name not in ("enabled", "rules") and getattr(old, name) != getattr(new, name)
    ]
    parts = ["on" if new.enabled else "off"]
    if fields:
        parts.append(f"changed {', '.join(fields)}")
    if old.rules != new.rules:
        names = {p.id: p.name for p in await repository.list_projects(session)}
        known = await roles.names(session)
        rules = [
            f"{r.group}: {_role_name(r.role, known)}"
            + (f" of {names.get(r.project_id)}" if r.project_id else "")
            for r in new.rules
        ]
        parts.append(f"groups {'; '.join(rules) or 'none'}")
    return ", ".join(parts)


@router.get("", response_model=SsoOut)
async def get_sso(request: Request, session: SessionDep) -> SsoOut:
    return await _view(session, request)


@router.put("/{kind}", response_model=SsoOut)
async def put_sso(
    kind: Kind, body: dict[str, Any], request: Request, session: SessionDep, admin: AdminUser
) -> SsoOut:
    saved = await config.load(session, MODELS[kind])
    if body.get("enabled") is False and not plan.has_feature(config.FEATURE):
        new = saved.model_copy(update={"enabled": False})  # without a license: off, and only that
    else:
        _need_license()
        new = config.with_saved_secret(_parse(kind, body), saved)
        await _check_rules(session, new, saved)
        if new.enabled and (why := new.missing()):
            raise _unprocessable(why)
    detail = await _changes(session, saved, new)
    if isinstance(new, Oidc) and saved.rules and not new.rules:
        # From groups to invitations (ADR 0039): what groups gave people becomes hand-set.
        await core_accounts.groups_removed(session)  # committed with the settings
    await config.save(session, new)
    await repository.record(
        session, admin.username, "settings.sso", target=NAMES[kind], detail=detail
    )
    return await _view(session, request)


@router.post("/{kind}/test", response_model=TestOut)
async def test_sso(kind: Kind, body: TestIn, session: SessionDep, admin: AdminUser) -> TestOut:
    """Try the values in the form before they are saved."""
    _need_license()
    saved = await config.load(session, MODELS[kind])
    provider = config.with_saved_secret(_parse(kind, body.settings), saved)
    for field, name in provider.NEEDED.items():
        if not getattr(provider, field):
            return TestOut(ok=False, message=f"Add the {name} first")
    member_of: tuple[str, ...] = ()
    try:
        if isinstance(provider, Oidc):
            message = await outbound.in_thread(protocol.test, provider)
        elif isinstance(provider, Saml):
            message = await outbound.in_thread(saml.test, provider)
        else:
            assert isinstance(provider, Ldap)  # noqa: S101 - for the type checker
            username = (body.username or "").strip()
            message, person, member_of = await outbound.in_thread(
                directory.test, provider, username
            )
            if person is not None:
                access = accounts.from_groups(provider.rules, person.groups)
                message += (
                    f". {username} gets: {await accounts.describe(session, access)}"
                    if access
                    else f". {username} is in none of the listed groups and cannot sign in"
                )
    except SignInError as exc:
        return TestOut(ok=False, message=exc.reason)
    return TestOut(ok=True, message=message, member_of=list(member_of))
