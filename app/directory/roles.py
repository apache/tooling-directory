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

"""Who holds the roles the directory's routes and pages check: from what the directory reads itself. ADMIN is a member
of LDAP's `cn=infrastructure-root` or `cn=tooling`, as BAT's admins are (`people.ADMIN_GROUPS`); SECRETARY holds the
Secretary's or the Assistant Secretary's office among the roster's current bodies - its record once it is of record,
the files until then - as BAT gives the role (`Roster._add_office_roles`). Anybody else with an account is known and
holds neither.

The groups and the offices are read with `refresh`, not at each check: a check is synchronous, and a role is a
search of LDAP and a request to the roster. Until the first `refresh` nobody holds either role; `app.tasks` reads
them at its start and every hour, the admins after each change to LDAP and the Secretaries after each change of the
roster.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import logging
from typing import Any, Final

from asfauthz.quart.service_http import RefusedError, UnavailableError
from asfauthz.roles import Holding, Role, Roles

from app.directory import people
from app.roster import client as roster_client

_LOGGER: Final = logging.getLogger(__name__)

GIVEN: Final[tuple[Role, ...]] = (Role.SECRETARY, Role.ADMIN)
"""The roles the directory gives."""

SECRETARY_OFFICES: Final[frozenset[str]] = frozenset({"Secretary", "Assistant Secretary"})
"""The offices whose holders hold the Secretary's role."""


@dataclasses.dataclass
class _Read:
    admins: frozenset[str] = frozenset()
    secretaries: frozenset[str] = frozenset()
    admins_at: datetime.datetime | None = None
    """When the admins were last read, or None where they have not been: none read is not none held."""
    secretaries_at: datetime.datetime | None = None


_READ: Final = _Read()


def secretaries_in(current: dict[str, Any]) -> frozenset[str]:
    """The holders of the Secretary's offices among the current bodies (`roster_client.current_bodies`), but the
    vacancy."""
    return frozenset(
        holder
        for body in current["bodies"]
        if body["name"] in SECRETARY_OFFICES and (holder := body.get("holder")) and holder != roster_client.VACANT
    )


async def refresh() -> None:
    """Read the admins from LDAP and the Secretaries from the roster again, the two at once. A part that cannot be
    read keeps what was read last, and is logged: a check goes on answering from it rather than refusing
    everybody."""
    await asyncio.gather(refresh_admins(), refresh_secretaries())


async def refresh_admins() -> None:
    """The admins read from LDAP again: after a change to LDAP, which may be to `cn=tooling`."""
    try:
        members: set[str] = set()
        for group in people.ADMIN_GROUPS:
            members.update(await people.group_members(group))
        _READ.admins, _READ.admins_at = frozenset(members), datetime.datetime.now(datetime.UTC)
    except UnavailableError as error:
        _LOGGER.warning("directory: the admins were not read again: %s", error)


async def refresh_secretaries() -> None:
    """The Secretaries read from the roster again: after a change of the roster, which may be a new Secretary."""
    try:
        _READ.secretaries = secretaries_in(await roster_client.current_bodies())
        _READ.secretaries_at = datetime.datetime.now(datetime.UTC)
    except UnavailableError as error:
        _LOGGER.warning("directory: the Secretaries were not read again: %s", error)
    except RefusedError as error:
        # a deployment error, or the roster checking the directory's JWT before the directory serves its keys
        _LOGGER.error("directory: the roster refused to say who the Secretaries are: %s", error)


def admins_read() -> tuple[int, datetime.datetime] | None:
    """How many hold the admin's role, and when `refresh` read them; None before it has. For the server status
    page, which names nobody."""
    return None if _READ.admins_at is None else (len(_READ.admins), _READ.admins_at)


def secretaries_read() -> tuple[int, datetime.datetime] | None:
    """How many hold the Secretary's role, and when `refresh` read them; None before it has."""
    return None if _READ.secretaries_at is None else (len(_READ.secretaries), _READ.secretaries_at)


class DirectorySource:
    """Answers at each check from the accounts the directory holds and the roles `refresh` read last."""

    def holding(self, uid: str) -> Holding | None:
        held = {role for role, uids in ((Role.SECRETARY, _READ.secretaries), (Role.ADMIN, _READ.admins)) if uid in uids}
        try:
            known = uid in people.known()
        except people.NotReadError:
            known = False
        return Holding(roles=frozenset(held)) if held or known else None


def roles() -> Roles:
    return Roles(DirectorySource())
