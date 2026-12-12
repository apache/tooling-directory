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

"""The directory as a service of its own: what its configuration requires and answers of the shared modules
(`asfauthz.quart.service_settings`), and the roles its routes check, read from what the directory reads itself
(`app.directory.roles`)."""

from __future__ import annotations

from typing import Any

import pydantic
import pytest
from asfauthz.quart.service_http import RefusedError, UnavailableError
from asfauthz.roles import Role
from asfauthz.service_identity import DIRECTORY

from app import config
from app.directory import people, roles
from app.roster import client as roster_client
from tests.fakes.cases import ACCOUNTS, holding, ldap_at, put_groups

URLS: dict[str, Any] = {"agenda": {"url": "https://agenda.example"}, "roster": {"url": "https://roster.example"}}


def test_the_directory_acts_publishes_and_runs_as_the_directory() -> None:
    configured = config.AppConfig.model_validate(URLS)

    assert configured.identity == DIRECTORY
    assert configured.hosted() == [DIRECTORY]
    assert configured.runs_here("app.directory.api.people")
    assert configured.identity_of("asfauthz.quart.service_callers") == DIRECTORY
    assert (configured.service_url("agenda"), configured.service_url("roster")) == (
        "https://agenda.example",
        "https://roster.example",
    )
    assert configured.service_url("directory") is None


@pytest.mark.parametrize("missing", ["agenda", "roster"])
def test_the_directory_needs_the_urls_of_bat_core_and_the_roster(missing) -> None:
    with pytest.raises(pydantic.ValidationError, match=missing):
        config.AppConfig.model_validate({section: value for section, value in URLS.items() if section != missing})


def _current(*offices: tuple[str, str | None]) -> dict[str, Any]:
    """The roster's current bodies (`roster_client.current_bodies`), as much of them as the roles read."""
    return {"bodies": [{"name": name, "holder": holder} for name, holder in offices]}


@pytest.fixture
async def ldap(monkeypatch) -> None:
    """The accounts and the service groups of the directory's cases, in LDAP and read: bob in infrastructure-root,
    mia in tooling."""
    put_groups(ldap_at(monkeypatch, ACCOUNTS))
    await people.refresh()
    holding(monkeypatch)


async def test_admins_are_infrastructure_root_and_tooling_and_secretaries_hold_the_offices(
    app, ldap, monkeypatch
) -> None:
    async def current_bodies() -> dict[str, Any]:
        return _current(("Secretary", "zed"), ("Assistant Secretary", "amy"), ("Treasurer", "bob"))

    monkeypatch.setattr(roster_client, "current_bodies", current_bodies)
    await roles.refresh()
    held = roles.roles()

    assert [uid for uid in ("bob", "mia", "zed", "amy") if held.holds(uid, Role.ADMIN)] == ["bob", "mia"]
    assert [uid for uid in ("bob", "mia", "zed", "amy") if held.holds(uid, Role.SECRETARY)] == ["zed", "amy"]
    assert held.knows("bob") and not held.holds("bob", Role.SECRETARY)


def test_an_office_vacant_makes_no_secretary() -> None:
    found = roles.secretaries_in(_current(("Assistant Secretary", roster_client.VACANT), ("Secretary", None)))

    assert found == frozenset()


async def test_the_secretaries_are_read_from_the_roster_s_current_bodies(app, ldap, roster_fake) -> None:
    """Over HTTP from the roster (`GET /api/roster/bodies`): the record once the roster is of record, the files until
    then, as BAT core reads its offices."""
    roster_fake.lists(
        {"id": "secretary", "kind": "executive-office", "name": "Secretary", "holder": "zed"},
        {"id": "assistantsecretary", "kind": "additional-office", "name": "Assistant Secretary", "holder": "amy"},
        {"id": "treasurer", "kind": "executive-office", "name": "Treasurer", "holder": "bob"},
    )

    await roles.refresh()

    assert roles._READ.secretaries == {"zed", "amy"}
    assert "GET /api/roster/bodies" in roster_fake.asked


async def test_an_account_the_directory_does_not_hold_is_unknown(app, ldap) -> None:
    assert not roles.roles().knows("nobody")
    assert roles.roles().knows("zed")


@pytest.mark.parametrize("error", [UnavailableError("not answering"), RefusedError(403, "not for you")])
async def test_what_cannot_be_read_again_keeps_what_was_read(app, ldap, monkeypatch, error) -> None:
    holding(monkeypatch, admins=("bob",), secretaries=("zed",))

    async def failing(*_args: object, **_kwargs: object) -> Any:
        raise error

    async def unavailable(*_args: object, **_kwargs: object) -> Any:
        raise UnavailableError("not answering")

    monkeypatch.setattr(people, "group_members", unavailable)
    monkeypatch.setattr(roster_client, "current_bodies", failing)
    await roles.refresh()

    assert roles.roles().holds("bob", Role.ADMIN)
    assert roles.roles().holds("zed", Role.SECRETARY)


async def test_the_roles_are_read_again_after_whatever_the_directory_hears(monkeypatch) -> None:
    """After the hourly catch-up and each listener's work, even where it failed: a change may be to who holds a
    role."""
    from app import directory, tasks

    read: list[str] = []

    async def refresh() -> None:
        read.append("roles")

    async def failing(*_args: object) -> None:
        raise RuntimeError("the database is locked")

    monkeypatch.setattr(roles, "refresh", refresh)
    monkeypatch.setattr(directory, "catch_up", failing)
    for heard in (tasks.catch_up_and_read_the_roles_again, tasks._then(failing, roles.refresh)):
        with pytest.raises(RuntimeError):
            await heard()

    assert read == ["roles", "roles"]


async def test_a_change_to_ldap_reads_the_admins_again_and_one_of_the_roster_the_secretaries(monkeypatch) -> None:
    """Each listener reads again the half of the roles its change can reach: LDAP's the admins, its groups, and the
    roster's the Secretaries, its offices - and not the other, a search of LDAP or the roster's bodies per event."""
    from app import directory, tasks

    read: list[str] = []

    async def heard(*_args: object) -> None:
        read.append("heard")

    for name in ("catch_up", "on_ldap_event", "reread"):
        monkeypatch.setattr(directory, name, heard)
    for half in ("admins", "secretaries"):
        monkeypatch.setattr(roles, f"refresh_{half}", lambda half=half: _appended(read, half))
    configured = config.AppConfig.model_validate(
        URLS | {"pubsub": {"url": "https://pubsub.example", "user": "user", "passwd": "password"}}
    )
    roster, ldap = tasks._listeners(configured)

    await roster._catch_up()
    await ldap._handle({"dn": "cn=tooling,ou=groups,ou=services,dc=apache,dc=org"})
    await ldap._catch_up()

    assert read == ["heard", "secretaries", "heard", "admins", "heard", "admins"]


async def _appended(read: list[str], half: str) -> None:
    read.append(half)
