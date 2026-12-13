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

"""The world the directory's tests start from: the accounts LDAP holds and the service groups, all synthetic, and
the suite's clock."""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Final

from app import config
from tests.fakes.ldap import SERVICES, Server, person_dn, stand_in

if TYPE_CHECKING:
    import pytest

NOW: Final = datetime.datetime(2025, 4, 1, 12, 0, tzinfo=datetime.UTC)
"""The suite's own today."""


ACCOUNTS: Final[dict[str, dict[str, list[str]]]] = {
    # LDAP's order, which is not uid order
    "zed": {"cn": ["Zoë Ångström"], "mail": ["zed@example.net"]},
    "amy": {"cn": ["李雷"]},
    "mia": {},
    "bob": {"cn": ["Bob"], "mail": ["bob@apache.org"]},
}
"""Accounts with a name outside ASCII, none, an address beside the one at apache.org, and none beside it."""


def ldap_at(monkeypatch: pytest.MonkeyPatch, accounts: dict[str, dict[str, list[str]]]) -> Server:
    """LDAP configured and reachable, in memory, holding `accounts`: not read until a test reads it. The server, for
    a world that puts more in it."""
    server = Server()
    for uid, attributes in accounts.items():
        server.put(person_dn(uid), objectClass=["person"], uid=[uid], **attributes)
    monkeypatch.setattr(
        config.get(), "ldap", config.LDAPConfig(uri="ldap://directory.invalid", binddn=server.writer, bindpw="")
    )
    stand_in(monkeypatch, server)
    return server


GROUPS: Final[dict[str, list[str]]] = {"board": ["zed", "amy"], "infrastructure-root": ["bob"], "tooling": ["mia"]}
"""The service groups the directory answers for (`people.ASKED_SERVICES`), as LDAP holds them."""

MADE: Final[dict[str, str]] = {"zed": "20240115093000Z", "amy": "20250301120000Z", "bob": "20090519000000Z"}
"""When LDAP made each account, as its generalized time: one a year before `NOW`, one a month before it, one on the
day LDAP gives accounts it did not make then (`people.NOT_WHEN_MADE`); mia has none."""


def put_groups(server: Server) -> None:
    """The service groups of `GROUPS` into `server`."""
    for group, uids in GROUPS.items():
        server.put(
            f"cn={group},{SERVICES}", objectClass=["groupOfNames"], cn=[group], member=[person_dn(u) for u in uids]
        )


def holding(
    monkeypatch: pytest.MonkeyPatch, *, admins: tuple[str, ...] = (), secretaries: tuple[str, ...] = ()
) -> None:
    """The roles as the directory read them last (`app.directory.roles`): who is an admin, and who the Secretary."""
    from app.directory import roles

    monkeypatch.setattr(
        roles,
        "_READ",
        roles._Read(admins=frozenset(admins), secretaries=frozenset(secretaries), admins_at=NOW, secretaries_at=NOW),
    )
