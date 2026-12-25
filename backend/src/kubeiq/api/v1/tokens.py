"""The signed-in user's personal API tokens: create (shown once), list, revoke (ADR 0018)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository, tokens
from kubeiq.auth.deps import Principal, SignedInUser
from kubeiq.auth.models import TokenCreated, TokenIn, TokenOut
from kubeiq.db.models import ApiToken, User
from kubeiq.db.session import get_session

router = APIRouter(prefix="/me/tokens", tags=["me"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _owner(session: AsyncSession, user: Principal) -> User:
    # Calls with the master key act as the built-in admin, who has a row to hang tokens on.
    row = await session.get(User, user.user_id)
    return row or await repository.ensure_admin(session, user.username)


def _out(row: ApiToken) -> TokenOut:
    return TokenOut(
        id=row.id,
        name=row.name,
        hint=f"{tokens.PREFIX}...{row.hint}",
        created_at=tokens.aware(row.created_at),
        expires_at=tokens.aware(row.expires_at) if row.expires_at else None,
        last_used_at=tokens.aware(row.last_used_at) if row.last_used_at else None,
        expired=tokens.expired(row),
    )


@router.get("", response_model=list[TokenOut])
async def list_tokens(user: SignedInUser, session: SessionDep) -> list[TokenOut]:
    owner = await _owner(session, user)
    return [_out(row) for row in await tokens.list_tokens(session, owner.id)]


@router.post("", response_model=TokenCreated, status_code=status.HTTP_201_CREATED)
async def create_token(body: TokenIn, user: SignedInUser, session: SessionDep) -> TokenCreated:
    owner = await _owner(session, user)
    existing = await tokens.list_tokens(session, owner.id)
    name = body.name.strip()
    taken = HTTPException(status.HTTP_409_CONFLICT, f"You already have a token named {name}")
    if any(row.name == name for row in existing):
        raise taken
    if len(existing) >= tokens.MAX_PER_USER:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"You have {tokens.MAX_PER_USER} tokens, the most allowed. Revoke one first",
        )
    try:
        row, value = await tokens.create(session, owner.id, name, body.expires_days)
    except IntegrityError as exc:  # the same name twice at the same moment
        await session.rollback()
        raise taken from exc
    until = f"expires {row.expires_at:%Y-%m-%d}" if row.expires_at else "never expires"
    await repository.record(
        session,
        user.username,
        "auth.token.create",
        target=f"token/{name}",
        detail=f"Read-only, ends in {row.hint}, {until}",
    )
    return TokenCreated(**_out(row).model_dump(), token=value)


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(token_id: str, user: SignedInUser, session: SessionDep) -> None:
    owner = await _owner(session, user)
    row = await session.get(ApiToken, token_id)
    if row is None or row.user_id != owner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Token not found")
    name, hint = row.name, row.hint
    await session.delete(row)
    await session.commit()
    await repository.record(
        session,
        user.username,
        "auth.token.revoke",
        target=f"token/{name}",
        detail=f"Ended in {hint}",
    )
