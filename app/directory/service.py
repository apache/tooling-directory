# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""What the directory reads and writes in its own database (`app.db`): its place in the
roster's changes, its audit log of LDAP, and the creation dates it answers before LDAP's."""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any, Final, cast

import sqlmodel
from sqlalchemy.dialects import sqlite
from sqlmodel import col

from app import db as database
from app.directory.tables import (
    AccountCreated,
    DirectoryAudit,
    PublicComparison,
    RosterCursor,
    SeenGroup,
    SeenPerson,
    SystemBanner,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sqlalchemy.engine import CursorResult

    from app.db.engine import Session


async def get_roster_cursor(consumer: str) -> RosterCursor:
    """Where `consumer` is in the roster's changes - at the start, where it has never read them."""
    async with database.session() as session:
        return await session.get(RosterCursor, consumer) or RosterCursor(consumer=consumer)


async def has_roster_cursor(consumer: str) -> bool:
    """Whether `consumer` has a place in the roster's changes at all, rather than the start a new database gives."""
    async with database.session() as session:
        return await session.get(RosterCursor, consumer) is not None


async def save_roster_cursor(cursor: RosterCursor) -> None:
    cursor.at = datetime.datetime.now(datetime.UTC)
    async with database.session() as session:
        await session.merge(cursor)
        await session.commit()


_UPSERTED: Final = 500
"""Rows in one statement: SQLite caps the parameters of one, and a first reading writes every account."""


async def save_directory_audit(
    rows: Sequence[DirectoryAudit],
    groups: Mapping[str, SeenGroup] | None = None,
    people: Mapping[str, SeenPerson | None] | None = None,
) -> None:
    """The audit log's new rows, and the last reading they were found against, in one transaction: a reading saved
    without its rows would be compared with next, and the change it held logged by none. `people` maps a uid to None
    for an account that is gone."""
    groups, people = groups or {}, people or {}
    if not (rows or groups or people):
        return
    present = [person for person in people.values() if person is not None]
    gone = [uid for uid, person in people.items() if person is None]
    async with database.session() as session:
        session.add_all(rows)
        await _upsert(session, SeenGroup, "dn", list(groups.values()))
        await _upsert(session, SeenPerson, "uid", present)
        if gone:
            await session.execute(sqlmodel.delete(SeenPerson).where(col(SeenPerson.uid).in_(gone)))
        await session.commit()


async def _upsert(
    session: Session, table: type[sqlmodel.SQLModel], key: str, values: Sequence[sqlmodel.SQLModel]
) -> None:
    """Each of `values` written over the row of its `key`, or added where there is none: one statement for many rows,
    where `session.merge` reads each row first."""
    for start in range(0, len(values), _UPSERTED):
        statement = sqlite.insert(table).values([value.model_dump() for value in values[start : start + _UPSERTED]])
        columns = {name: statement.excluded[name] for name in table.model_fields if name != key}
        await session.execute(statement.on_conflict_do_update(index_elements=[key], set_=columns))


async def get_seen_groups() -> dict[str, SeenGroup]:
    """The last reading of each group the directory watches, by dn: none before the first reading."""
    async with database.session() as session:
        return {row.dn: row for row in (await session.execute(sqlmodel.select(SeenGroup))).scalars().all()}


async def get_seen_people() -> dict[str, SeenPerson]:
    """The last reading of each account, by uid: none before the first reading."""
    async with database.session() as session:
        return {row.uid: row for row in (await session.execute(sqlmodel.select(SeenPerson))).scalars().all()}


async def get_directory_audit_row(row_id: int) -> DirectoryAudit | None:
    async with database.session() as session:
        return await session.get(DirectoryAudit, row_id)


async def get_later_directory_audit_row(row: DirectoryAudit) -> DirectoryAudit | None:
    """A change logged after `row` to the same person in the same attribute of the same entry, where there
    is one: what LDAP holds of them now follows that one, not `row`. Only one made round the roster: one the
    directory made itself is no change to settle, and an undo it overtook is one LDAP already has."""
    async with database.session() as session:
        statement = (
            sqlmodel.select(DirectoryAudit)
            .where(
                col(DirectoryAudit.id) > row.id,
                col(DirectoryAudit.entry) == row.entry,
                col(DirectoryAudit.attribute) == row.attribute,
                col(DirectoryAudit.value) == row.value,
                col(DirectoryAudit.unexpected).is_(True),
            )
            .order_by(col(DirectoryAudit.id))
            .limit(1)
        )
        return (await session.execute(statement)).scalars().first()


async def save_directory_audit_settlement(row: DirectoryAudit) -> bool:
    """How one unexpected change was settled, by whom and when - the row's settlement and nothing else.
    False where the row was settled already: the first settlement stands."""
    async with database.session() as session:
        result = await session.execute(
            sqlmodel.update(DirectoryAudit)
            .where(col(DirectoryAudit.id) == row.id, col(DirectoryAudit.settled_how).is_(None))
            .values(settled_how=row.settled_how, settled_by=row.settled_by, settled_at=row.settled_at)
        )
        await session.commit()
        # an UPDATE always gets a cursor back
        return cast("CursorResult[Any]", result).rowcount == 1


async def get_directory_audit(limit: int, *, unexpected: bool = False) -> Sequence[DirectoryAudit]:
    """The newest rows of the directory's audit log, newest first; with `unexpected`, only the changes
    somebody else made to a group the directory writes that are not settled yet."""
    async with database.session() as session:
        statement = sqlmodel.select(DirectoryAudit)
        if unexpected:
            statement = statement.where(col(DirectoryAudit.unexpected), col(DirectoryAudit.settled_how).is_(None))
        statement = statement.order_by(col(DirectoryAudit.id).desc()).limit(limit)
        return (await session.execute(statement)).scalars().all()


async def get_accounts_created() -> Mapping[str, AccountCreated]:
    """Every creation date the directory answers before LDAP's, by uid."""
    async with database.session() as session:
        rows = (await session.execute(sqlmodel.select(AccountCreated))).scalars().all()
    return {row.uid: row for row in rows}


async def get_public_comparisons() -> Mapping[str, PublicComparison]:
    """The last comparison of each public file with Whimsy's, by file."""
    async with database.session() as session:
        rows = (await session.execute(sqlmodel.select(PublicComparison))).scalars().all()
    return {row.name: row for row in rows}


async def save_public_comparison(row: PublicComparison) -> None:
    async with database.session() as session:
        await session.merge(row)
        await session.commit()


async def get_system_banner() -> SystemBanner | None:
    """The banner in force: the newest row, or None where no admin has set one."""
    async with database.session() as session:
        statement = sqlmodel.select(SystemBanner).order_by(col(SystemBanner.id).desc()).limit(1)
        return (await session.execute(statement)).scalars().one_or_none()


async def get_system_banner_history(limit: int = 20) -> list[SystemBanner]:
    """The messages set before, newest first, each once - the newest row that said it - for an admin to use again.
    An empty message is a clear, and nothing to use again."""
    async with database.session() as session:
        newest = (
            sqlmodel.select(sqlmodel.func.max(SystemBanner.id))
            .where(SystemBanner.message != "")
            .group_by(col(SystemBanner.message))
        )
        statement = (
            sqlmodel.select(SystemBanner)
            .where(col(SystemBanner.id).in_(newest))
            .order_by(col(SystemBanner.id).desc())
            .limit(limit)
        )
        return list((await session.execute(statement)).scalars().all())


async def get_system_banner_by_id(banner_id: int) -> SystemBanner | None:
    async with database.session() as session:
        return await session.get(SystemBanner, banner_id)


async def set_system_banner(message: str, read_only: bool, set_by: str) -> SystemBanner:
    """Put a banner in force, as a new row. An empty message with `read_only` off clears it."""
    async with database.session() as session:
        row = SystemBanner(message=message, read_only=read_only, set_by=set_by)
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return row
