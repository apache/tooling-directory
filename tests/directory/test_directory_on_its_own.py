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

"""What the directory does as a service of its own that it did not inside BAT: it refuses to replay the roster's
whole log into LDAP from a database that is not BAT's copy, and it keeps people's names and addresses out of the
log where an answer of the roster's or an entry of LDAP's carries them."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import bonsai
import pytest
from asfauthz.quart.service_http import UnavailableError

from app import directory
from app.directory import ldap, people
from app.directory import service as directory_service
from app.roster import client as roster_client
from tests.fakes.cases import holding
from tests.fakes.fixtures import bat, roster_fake
from tests.fakes.ldap import Server, stand_in

if TYPE_CHECKING:
    from tests.fakes.roster import RosterFake
    from tests.fakes.serving import BatCore

__all__ = ["bat", "roster_fake"]

LDAP = {"uri": "ldap://directory.invalid", "binddn": "cn=directory,dc=apache,dc=org", "bindpw": ""}


@pytest.fixture
def services(roster_fake: RosterFake, bat: BatCore, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The services, and LDAP configured from the start, as a deployment has it: in memory, and empty."""
    stand_in(monkeypatch, Server())
    return {"agenda": {"url": bat.url}, "roster": {"url": roster_fake.url}, "ldap": LDAP}


def _joined(fake: RosterFake) -> None:
    fake.change(body_id="arbustum", body_kind="pmc", body_name="Arbustum", change="committer-joined", uid="ana")


async def test_a_new_database_with_ldap_applies_nothing_of_the_roster_s_log(running_app, roster_fake, monkeypatch):
    """It would carry every change the roster ever made into LDAP again: it says why it applies none instead."""
    carried: list[Any] = []

    async def carry_out(change: Any) -> None:
        carried.append(change)

    monkeypatch.setattr(directory.write, "carry_out", carry_out)
    _joined(roster_fake)

    async with running_app.app_context():
        await directory.catch_up()

    assert directory.idle() == directory.NO_PLACE
    assert (carried, roster_fake.asked.count("GET /api/roster/changes?after=0&limit=1000")) == ([], 0)


async def test_a_database_with_a_place_in_the_log_applies_from_there(running_app, roster_fake, monkeypatch):
    async with running_app.app_context():
        await directory_service.save_roster_cursor(directory_service.RosterCursor(consumer=directory.CONSUMER))
        await directory.find_its_place()

    assert directory.idle() is None


async def test_an_account_with_no_uid_is_left_out_without_its_name(caplog) -> None:
    entry = bonsai.LDAPEntry("cn=Zoe Angstrom,ou=people,dc=apache,dc=org")
    entry["cn"] = ["Zoe Angstrom"]
    entry["mail"] = ["zoe@example.net"]

    with caplog.at_level(logging.WARNING):
        person = ldap.People(ldap_entry=entry).person()

    assert person is None
    assert "no uid" in caplog.text
    assert "Zoe" not in caplog.text and "zoe@example.net" not in caplog.text


async def test_an_answer_of_the_roster_s_that_does_not_parse_says_where_and_not_what(app, roster_fake) -> None:
    roster_fake.answer("bodies", 200, {"bodies": [], "written": {"zoe": {"name": "Zoe Angstrom", "mail": "z@x.net"}}})

    async with app.app_context():
        with pytest.raises(UnavailableError) as raised:
            await roster_client.current_bodies()

    assert "written.zoe" in str(raised.value)
    assert "Zoe" not in str(raised.value) and "z@x.net" not in str(raised.value)


@pytest.mark.parametrize(("roles_given", "status"), [((), 403), (("secretary",), 403), (("admin",), 200)])
async def test_the_status_is_an_admin_s_alone_of_those_signed_in(
    authenticated_client, monkeypatch, roles_given, status
):
    holding(
        monkeypatch,
        admins=("bob",) if "admin" in roles_given else (),
        secretaries=("bob",) if "secretary" in roles_given else (),
    )
    client = await authenticated_client("bob")

    answer = await client.get("/api/directory/status")

    assert answer.status_code == status


def test_the_revision_that_was_bat_s_copy_cannot_be_undone(tmp_path) -> None:
    """The way down passes 0001, which drops the audit log and the directory's place in the roster's changes."""
    import alembic.command

    from app import db

    configured = db.alembic_config(tmp_path / "directory.db")
    alembic.command.upgrade(configured, "head")

    with pytest.raises(RuntimeError, match="cannot be undone"):
        alembic.command.downgrade(configured, "base")


@pytest.mark.parametrize(
    "path", ["/api/directory/people", "/api/directory/accounts-created", "/api/directory/projects/arbustum/members"]
)
async def test_every_account_at_once_is_the_secretary_s_and_an_admin_s_of_those_signed_in(
    running_app, authenticated_client, bat, monkeypatch, path
) -> None:
    """Refused to a member with no role here, by the role and not as somebody unknown; BAT core reads it by its
    JWT."""
    monkeypatch.setattr(people, "known", lambda: {"bob": None})
    client = await authenticated_client("bob")

    refused = await client.get(path)
    as_bat = await running_app.test_client().get(path, headers={"Authorization": bat.bearer()})
    holding(monkeypatch, secretaries=("bob",))
    let_in = await client.get(path)

    assert refused.status_code == 403
    assert "Only users with role" in await refused.get_data(as_text=True)
    assert let_in.status_code != 403
    assert as_bat.status_code != 403


async def test_one_account_and_its_groups_are_anyone_s_signed_in(authenticated_client, monkeypatch) -> None:
    """What BAT's person page asks with the reader's session: a member with no role here gets past the guard."""
    monkeypatch.setattr(people, "known", lambda: {"bob": None})
    client = await authenticated_client("bob")

    for path in ("/api/directory/people/nobody", "/api/directory/people/nobody/groups"):
        assert (await client.get(path)).status_code not in (401, 403), path


class _Sent:
    """bonsai's connection under the real `ldap.Connection`: it answers one group, and records what is sent."""

    def __init__(self, group: bonsai.LDAPEntry) -> None:
        self.group = group
        self.sent: list[str] = []

    async def search(self, base: str, scope: Any, filter_exp: str | None, attrlist: list[str], timeout: float) -> Any:
        return [self.group] if filter_exp == "cn=pmc-chairs" else []

    async def add(self, entry: bonsai.LDAPEntry, timeout: float) -> None:
        self.sent.append(f"add {entry.dn}")


async def test_an_undo_in_dev_mode_is_refused_and_sends_nothing(authenticated_client, monkeypatch) -> None:
    """Through the real `ldap.Connection`: not a 503 to try again later, but a write this instance never makes. The
    change stays unsettled."""
    import contextlib

    from app import config
    from app.directory import audit
    from app.directory.tables import DirectoryAudit

    group = bonsai.LDAPEntry(audit.dn_of_service("pmc-chairs"))
    group["cn"] = ["pmc-chairs"]
    group["member"] = ["uid=bt,ou=people,dc=apache,dc=org", "uid=sneaky,ou=people,dc=apache,dc=org"]
    bonsai_connection = _Sent(group)

    @contextlib.asynccontextmanager
    async def connect() -> Any:
        yield ldap.Connection(bonsai_connection)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(ldap, "connect", connect)
    monkeypatch.setattr(people, "known", lambda: {"dle": None})
    holding(monkeypatch, secretaries=("dle",))
    await directory_service.save_directory_audit(
        [DirectoryAudit(entry=str(group.dn), attribute="member", change="added", value="sneaky", unexpected=True)]
    )
    [row] = await directory_service.get_directory_audit(1)
    monkeypatch.setattr(config.get().base, "dev_mode", True)
    secretary = await authenticated_client("dle")

    undone = await secretary.post(f"/api/directory/audit/{row.id}/undo")

    assert undone.status_code == 409
    assert "dev mode writes no LDAP" in await undone.get_data(as_text=True)
    assert bonsai_connection.sent == []
    assert [unsettled.id for unsettled in await directory_service.get_directory_audit(1, unexpected=True)] == [row.id]
