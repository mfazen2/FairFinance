"""User provisioning keyed only by the Auth0 subject."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Protocol

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.models.user import User


@dataclass(frozen=True)
class LocalUser:
    """Application-facing user record without ORM or profile data."""

    id: uuid.UUID
    auth0_sub: str
    created_at: datetime


class UserStore(Protocol):
    async def get_or_create(self, auth0_sub: str) -> LocalUser:
        """Return the local user for ``auth0_sub``, creating it once if needed."""


def _to_local(user: User) -> LocalUser:
    return LocalUser(id=user.id, auth0_sub=user.auth0_sub, created_at=user.created_at)


class SqlAlchemyUserStore:
    """Postgres-backed, race-safe just-in-time user provisioning."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_or_create(self, auth0_sub: str) -> LocalUser:
        existing = await self._session.scalar(select(User).where(User.auth0_sub == auth0_sub))
        if existing is not None:
            return _to_local(existing)

        statement = (
            insert(User)
            .values(auth0_sub=auth0_sub)
            .on_conflict_do_nothing(index_elements=[User.auth0_sub])
            .returning(User)
        )
        created = (await self._session.execute(statement)).scalar_one_or_none()
        if created is None:
            # Another request won the unique-key race; read the committed row.
            created = await self._session.scalar(select(User).where(User.auth0_sub == auth0_sub))

        if created is None:
            raise RuntimeError("User provisioning failed")

        await self._session.commit()
        return _to_local(created)


async def get_user_store(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> UserStore:
    return SqlAlchemyUserStore(session)
