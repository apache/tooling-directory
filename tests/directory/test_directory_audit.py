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

"""The directory as who a uid is, its audit log of LDAP, and its daily comparison with the roster.

LDAP is faked at the connection: a search answers the entries a dict holds, in the shape bonsai gives
them, so what is tested includes reading `member`, `owner` and `modifiersName` out of an entry.
"""

from __future__ import annotations

import asyncio
import datetime
import re
import types
from typing import TYPE_CHECKING, Any

import bonsai
import pytest

from app import config
from app.directory import audit, dns, drift, ldap, people, settle
from app.directory import service as directory_service
from app.directory.people import Person
from app.directory.tables import DirectoryAudit
from app.roster import client as roster_client
from app.roster.record import Body, Former, Kind, Membership
from tests.fakes.cases import holding

if TYPE_CHECKING:
    from tests.fakes.roster import RosterFake

PEOPLE = "ou=people,dc=apache,dc=org"


def dn(uid: str) -> str:
    return f"uid={uid},{PEOPLE}"


class FakeLDAP:
    """Groups by parent and cn, each `{member, owner, modifiersName}`; accounts by uid."""

    def __init__(self) -> None:
        self.groups: dict[str, dict[str, dict[str, list[str]]]] = {
            audit.PROJECTS: {
                "arbustum": {"member": [dn("bt"), dn("rwest")], "owner": [dn("bt")]},
                "podling": {"member": [dn("someone")], "owner": []},
            },
            audit.SERVICES: {
                "pmc-chairs": {"member": [dn("bt")]},
                "board": {"member": [dn("director")]},
                "infrastructure-root": {"member": [dn("root")]},
            },
        }
        self.people: dict[str, Person] = {
            "bt": Person(uid="bt", name="Bea Tree", mail=("bt@apache.org",)),
            "rwest": Person(uid="rwest", name="Rae West", mail=("rwest@apache.org",)),
        }
        self.filters: list[str] = []

    def change(self, parent: str, cn: str, attribute: str, uids: list[str], by: str | None) -> None:
        group = self.groups[parent][cn]
        group[attribute] = [dn(uid) for uid in uids]
        group["modifiersName"] = [by] if by is not None else []

    def entries(self, base: str, filter_exp: str) -> list[dict[str, list[str]]]:
        self.filters.append(filter_exp)
        groups = self.groups.get(base, {})
        if filter_exp == "cn=*":
            wanted = list(groups)
        else:
            wanted = re.findall(r"cn=([^)]+)", filter_exp)
        return [{"cn": [cn], **groups[cn]} for cn in wanted if cn in groups]


class FakeConnection:
    def __init__(self, fake: FakeLDAP) -> None:
        self.fake = fake

    async def search(self, base: str, filter_exp: str, attrlist: list[str]) -> list[dict[str, list[str]]]:
        return [{k: v for k, v in entry.items() if k in attrlist} for entry in self.fake.entries(base, filter_exp)]

    async def __aenter__(self) -> FakeConnection:
        return self

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False


@pytest.fixture
def fake(app, monkeypatch) -> FakeLDAP:
    """A configured directory over `FakeLDAP`, nothing read yet, and the audit log collected in a list
    at `fake.logged`."""
    fake = FakeLDAP()
    monkeypatch.setattr(
        config.get(), "ldap", config.LDAPConfig(uri="ldap://example.invalid", binddn=dn("agenda"), bindpw="")
    )
    monkeypatch.setattr(ldap, "connect", lambda: FakeConnection(fake))

    async def all_people() -> list[tuple[Person, None]]:
        return [(person, None) for person in fake.people.values()]

    async def find_person(filter_exp: str, conn: Any) -> Any:
        # LDAP matches a uid whatever its case, and answers it as stored
        person = fake.people.get(filter_exp.removeprefix("uid=").lower())
        return None if person is None else types.SimpleNamespace(person=lambda: person, created=lambda: None)

    monkeypatch.setattr(ldap, "retrieve_all_people", all_people)
    monkeypatch.setattr(ldap.People, "find_one", find_person)

    fake.logged = []  # type: ignore[attr-defined]

    async def save(rows: list[DirectoryAudit]) -> None:
        fake.logged.extend(rows)  # type: ignore[attr-defined]

    monkeypatch.setattr(directory_service, "save_directory_audit", save)
    people.forget()
    audit.forget()
    yield fake
    people.forget()
    audit.forget()


@pytest.fixture(autouse=True)
def held(monkeypatch) -> None:
    """The roles the directory's API checks (`app.directory.roles`): dle the Secretary and halldor an admin."""
    holding(monkeypatch, admins=("halldor",), secretaries=("dle",))


@pytest.fixture
def director(monkeypatch) -> None:
    """jorn, a director: an account the directory knows, and so refused by a role rather than as nobody."""
    jorn = Person(uid="jorn", name="Jorn Director", mail=("jorn@apache.org",))
    monkeypatch.setattr(people, "known", lambda: {"jorn": jorn})


@pytest.fixture
def record(roster_fake) -> dict[str, Body]:
    """The roster's record, Arbustum and the board, as the directory reads it over HTTP. A test that changes a
    body serves the record again (`served`)."""
    bodies = {
        "arbustum": Body(
            id="arbustum",
            kind=Kind.PMC,
            name="Arbustum",
            chair="bt",
            pmc=[Membership(uid="bt")],
            committers=[Membership(uid="rwest")],
        ),
        "board": Body(id="board", kind=Kind.BOARD, name="Board of Directors", pmc=[Membership(uid="director")]),
    }

    served(roster_fake, bodies)
    return bodies


def served(roster_fake: RosterFake, record: dict[str, Body]) -> None:
    """`record`, and nothing else, as the roster's record answers it."""
    roster_fake.bodies.clear()
    for body in record.values():
        roster_fake.body(body.document())


@pytest.fixture
def of_record(app, monkeypatch) -> None:
    """The roster of record: a PMC's group is the directory's to write, and nobody else's."""
    monkeypatch.setattr(config.get().roster, "of_record", True)


def logged(fake: FakeLDAP) -> list[tuple[str, str, str | None, str | None, bool]]:
    return [(row.attribute, row.change, row.value, row.by, row.unexpected) for row in fake.logged]  # type: ignore[attr-defined]


# --- who a uid is -------------------------------------------------------------------------------


def test_nobody_is_known_before_ldap_is_read_rather_than_everybody_unknown(fake) -> None:
    with pytest.raises(people.NotReadError):
        people.known()


def test_without_ldap_configured_the_directory_knows_nobody_and_says_so(app, monkeypatch) -> None:
    monkeypatch.setattr(config.get(), "ldap", None)
    people.forget()

    assert people.known() == {}


async def test_the_first_read_is_where_the_directory_starts_and_reports_no_change(fake) -> None:
    assert await people.refresh() == []
    assert people.find("bt") == people.Person(uid="bt", name="Bea Tree", mail=("bt@apache.org",))


async def test_a_read_again_answers_who_changed_since_the_last(fake) -> None:
    await people.refresh()
    fake.people["bt"] = Person(uid="bt", name="Bea Treeman", mail=("bt@apache.org",))
    fake.people["new"] = Person(uid="new", name="New Person", mail=())
    del fake.people["rwest"]

    changes = await people.refresh()

    assert [(c.uid, c.before is None, c.after is None) for c in changes] == [
        ("bt", False, False),
        ("new", True, False),
        ("rwest", False, True),
    ]


async def test_one_person_read_again_leaves_the_mapping_a_reader_holds_alone(fake) -> None:
    await people.refresh()
    held = people.known()
    fake.people["bt"] = Person(uid="bt", name="Bea Treeman", mail=("bt@apache.org",))

    changed = await people.refresh_person("bt")

    assert changed is not None and changed.after is not None and changed.after.name == "Bea Treeman"
    assert held["bt"].name == "Bea Tree", "a reader walking the old mapping would see it change under it"
    assert people.find("bt").name == "Bea Treeman"  # type: ignore[union-attr]


async def test_one_person_before_the_first_read_is_left_to_that_read(fake) -> None:
    assert await people.refresh_person("bt") is None
    with pytest.raises(people.NotReadError):
        people.known()


# --- the audit log ------------------------------------------------------------------------------


async def test_a_change_somebody_else_makes_to_a_group_the_directory_writes_is_unexpected(
    fake, record, of_record
) -> None:
    await audit.reread()
    fake.change(audit.PROJECTS, "arbustum", "member", ["bt", "rwest", "sneaky"], dn("whimsyuser"))

    assert await audit.observe(f"cn=arbustum,{audit.PROJECTS}") is True

    assert logged(fake) == [("member", "added", "sneaky", "whimsyuser", True)]


async def test_a_change_the_directory_made_itself_is_not_unexpected(fake, record) -> None:
    await audit.reread()
    fake.change(audit.SERVICES, "board", "member", ["director", "seated"], dn("agenda"))

    await audit.observe(f"cn=board,{audit.SERVICES}")

    assert logged(fake) == [("member", "added", "seated", "agenda", False)]


async def test_a_group_the_directory_does_not_write_is_logged_and_not_unexpected(fake, record) -> None:
    await audit.observe(f"cn=podling,{audit.PROJECTS}")
    fake.change(audit.PROJECTS, "podling", "member", [], dn("mentor"))

    await audit.observe(f"cn=podling,{audit.PROJECTS}")

    assert logged(fake) == [("member", "removed", "someone", "mentor", False)]


async def test_the_first_reading_of_a_group_logs_nothing(fake, record) -> None:
    assert await audit.observe(f"cn=arbustum,{audit.PROJECTS}") is False
    assert logged(fake) == []


async def test_an_event_naming_an_account_logs_how_it_changed(fake, record) -> None:
    await audit.reread()
    fake.people["bt"] = Person(uid="bt", name="Bea Treeman", mail=("bt@apache.org",))

    await audit.observe(dn("bt"))

    assert [(r.entry, r.attribute, r.before, r.value) for r in fake.logged] == [  # type: ignore[attr-defined]
        (dn("bt"), "name", "Bea Tree", "Bea Treeman")
    ]


@pytest.mark.parametrize("event", [None, "", "cn=something,ou=other,dc=apache,dc=org", "garbage"])
async def test_an_event_naming_nothing_the_directory_reads_changes_nothing(fake, record, event) -> None:
    await audit.reread()

    assert await audit.observe(event) is False
    assert logged(fake) == []


async def test_an_event_spelt_in_capitals_is_the_same_group(fake, record, of_record) -> None:
    await audit.reread()
    fake.change(audit.PROJECTS, "arbustum", "owner", [], dn("whimsyuser"))

    await audit.observe("CN=Arbustum, OU=project, OU=groups, DC=apache, DC=org")

    assert logged(fake) == [("owner", "removed", "bt", "whimsyuser", True)]


async def test_a_read_again_logs_what_changed_while_nobody_announced_it(fake, record) -> None:
    assert await audit.reread() == 0
    fake.change(audit.SERVICES, "pmc-chairs", "member", [], dn("someone"))
    fake.people["rwest"] = Person(uid="rwest", name="Rae Westwood", mail=("rwest@apache.org",))

    assert await audit.reread() == 2

    assert sorted(logged(fake)) == [
        ("member", "removed", "bt", "someone", True),
        ("name", "changed", "Rae Westwood", None, False),
    ]


async def test_the_directorys_own_write_is_logged_with_the_roster_change(fake, record) -> None:
    before = audit.Group(members=frozenset({"director"}))
    after = audit.Group(members=frozenset({"director", "seated"}))

    await audit.wrote(audit.dn_of_service("board"), before, after, 42)

    assert [(r.value, r.by, r.roster_change, r.unexpected) for r in fake.logged] == [  # type: ignore[attr-defined]
        ("seated", "directory", 42, False)
    ]


async def test_a_group_the_directory_wrote_is_compared_with_what_it_wrote(fake, record) -> None:
    await audit.reread()
    await audit.wrote(
        audit.dn_of_service("board"),
        audit.Group(members=frozenset({"director"})),
        audit.Group(members=frozenset({"director", "seated"})),
        42,
    )
    fake.change(audit.SERVICES, "board", "member", ["director", "seated"], dn("agenda"))
    fake.logged.clear()  # type: ignore[attr-defined]

    await audit.observe(f"cn=board,{audit.SERVICES}")

    assert logged(fake) == [], "its own write, heard back on the change event, is not a change again"


# --- the daily comparison -----------------------------------------------------------------------


def _as_read(record: dict[str, Body]) -> dict[str, roster_client.Body]:
    """The record as the daily comparison has it: each body as the roster's client answers it."""
    return {body_id: roster_client.Body.model_validate(body.document()) for body_id, body in record.items()}


def test_groups_holding_what_the_roster_says_differ_in_nothing(record) -> None:
    groups = {
        dns.dn_of_project("arbustum"): audit.Group(
            members=frozenset({"bt", "rwest", "former"}), owners=frozenset({"bt"})
        ),
        audit.dn_of_service("pmc-chairs"): audit.Group(members=frozenset({"bt"})),
        audit.dn_of_service("board"): audit.Group(members=frozenset({"director"})),
    }

    assert drift.differences(_as_read(record), groups) == []


def test_every_way_a_group_can_differ_from_the_roster_is_said(record) -> None:
    groups = {
        dns.dn_of_project("arbustum"): audit.Group(members=frozenset({"other"}), owners=frozenset({"other"})),
        audit.dn_of_service("pmc-chairs"): audit.Group(members=frozenset({"oldchair"})),
    }

    assert drift.differences(_as_read(record), groups) == [
        f"{dns.dn_of_project('arbustum')}: on the PMC and not an owner: bt",
        f"{dns.dn_of_project('arbustum')}: an owner and not on the PMC: other",
        f"{dns.dn_of_project('arbustum')}: on the PMC or a committer and not a member: bt, rwest",
        f"{audit.dn_of_service('pmc-chairs')}: missing bt",
        f"{audit.dn_of_service('pmc-chairs')}: should not hold oldchair",
        f"{audit.dn_of_service('board')}: no such group",
    ]


def test_a_vacant_chair_and_an_ended_pmc_expect_nobody_in_pmc_chairs(record) -> None:
    record["arbustum"].chair = "notinavail"
    record["gone"] = Body(id="gone", kind=Kind.PMC, name="Gone", chair="oldchair", retired="2020-01-01")
    del record["board"]
    groups = {
        dns.dn_of_project("arbustum"): audit.Group(members=frozenset({"bt", "rwest"}), owners=frozenset({"bt"})),
        audit.dn_of_service("pmc-chairs"): audit.Group(),
    }

    assert drift.differences(_as_read(record), groups) == []


async def test_the_comparison_reads_ldap_and_is_kept_for_the_status_page(fake, record) -> None:
    fake.change(audit.SERVICES, "board", "member", [], None)

    result = await drift.compare()

    assert result.differences == [f"{audit.dn_of_service('board')}: missing director"]
    assert drift.last_drift() is result


# --- the people API -----------------------------------------------------------------------------


async def test_the_people_api_answers_503_until_ldap_is_read_then_each_account(authenticated_client, fake) -> None:
    client = await authenticated_client("dle")
    people.forget()

    assert (await client.get("/api/directory/people")).status_code == 503
    assert (await client.get("/api/directory/people/bt")).status_code == 503

    await people.refresh()

    everyone = await client.get("/api/directory/people")
    assert everyone.status_code == 200
    assert [p["uid"] for p in await everyone.get_json()] == ["bt", "rwest"]
    one = await client.get("/api/directory/people/bt")
    assert await one.get_json() == {"uid": "bt", "name": "Bea Tree", "mail": ["bt@apache.org"]}
    assert (await client.get("/api/directory/people/nobody")).status_code == 404


# --- what the adversarial pass found ------------------------------------------------------------


async def test_until_the_roster_is_of_record_whimsy_writing_a_pmcs_group_is_not_unexpected(fake, record) -> None:
    """A PMC's roster is committee-info.txt's until the flip, and Whimsy writes its group as it is edited."""
    await audit.reread()
    fake.change(audit.PROJECTS, "arbustum", "member", ["bt", "rwest", "newbie"], dn("whimsyuser"))
    fake.change(audit.SERVICES, "pmc-chairs", "member", ["bt", "notachair"], dn("whimsyuser"))

    await audit.observe(f"cn=arbustum,{audit.PROJECTS}")
    await audit.observe(f"cn=pmc-chairs,{audit.SERVICES}")

    assert logged(fake) == [
        ("member", "added", "newbie", "whimsyuser", False),
        ("member", "added", "notachair", "whimsyuser", True),
    ]


async def test_a_change_the_directory_never_saw_is_logged_before_its_own_write_absorbs_it(
    fake, record, of_record
) -> None:
    await audit.reread()
    before = audit.Group(members=frozenset({"bt", "rwest", "sneaky"}), owners=frozenset({"bt"}))
    after = audit.Group(members=frozenset({"bt", "rwest", "sneaky", "newbie"}), owners=frozenset({"bt"}))

    await audit.wrote(dns.dn_of_project("arbustum"), before, after, 7)

    assert logged(fake) == [
        ("member", "added", "sneaky", None, True),
        ("member", "added", "newbie", "directory", False),
    ]


async def test_a_reading_of_a_group_waits_for_a_write_under_way(fake, record) -> None:
    await audit.reread()
    async with audit.LOCK:
        reading = asyncio.create_task(audit.observe(f"cn=board,{audit.SERVICES}"))
        for _ in range(10):
            await asyncio.sleep(0)
        assert not reading.done(), "it read the group between the write and its logging"
    await reading


async def test_a_reading_of_one_account_waits_for_a_full_read_under_way(fake) -> None:
    await people.refresh()
    async with people._LOCK:
        reading = asyncio.create_task(people.refresh_person("bt"))
        for _ in range(10):
            await asyncio.sleep(0)
        assert not reading.done(), "a full read finishing after it would put the older account back"
    await reading


async def test_a_renamed_pmcs_group_still_under_its_old_name_is_the_directorys(
    fake, record, of_record, roster_fake
) -> None:
    record["arbustum"].name = "Shrubbery"
    record["arbustum"].former = [Former(id="arbustum", name="Arbustum")]
    served(roster_fake, record)
    await audit.reread()
    fake.change(audit.PROJECTS, "arbustum", "owner", ["bt", "sneaky"], dn("whimsyuser"))

    await audit.observe(f"cn=arbustum,{audit.PROJECTS}")

    assert logged(fake) == [("owner", "added", "sneaky", "whimsyuser", True)]
    differences = (await drift.compare()).differences
    assert not any("no such group" in line for line in differences), differences


async def test_a_write_whose_logging_fails_is_still_a_write(fake, record, monkeypatch) -> None:
    async def refuse(rows: list[DirectoryAudit]) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(directory_service, "save_directory_audit", refuse)

    await audit.wrote(audit.dn_of_service("board"), audit.Group(), audit.Group(members=frozenset({"x"})), 1)


def test_a_project_group_with_no_owner_attribute_has_no_owners() -> None:
    class NoOwner:
        member_uids = ("bt",)

        @property
        def owner_uids(self) -> list[str]:
            raise KeyError("Key 'owner' is not in the LDAPEntry.")

    assert audit.Group.of(NoOwner()) == audit.Group(members=frozenset({"bt"}))  # type: ignore[arg-type]


async def test_an_account_named_in_capitals_is_the_one_account(fake, record) -> None:
    await audit.reread()
    fake.people["bt"] = Person(uid="bt", name="Bea Treeman", mail=("bt@apache.org",))

    await audit.observe(f"uid=BT,{PEOPLE}")

    assert sorted(people.known()) == ["bt", "rwest"]


async def test_the_directorys_account_spelt_another_way_is_still_the_directory(fake, record, monkeypatch) -> None:
    monkeypatch.setattr(
        config.get(),
        "ldap",
        config.LDAPConfig(uri="ldap://x", binddn="uid=Agenda, ou=people, dc=apache, dc=org", bindpw=""),
    )
    await audit.reread()
    fake.change(audit.SERVICES, "board", "member", ["director", "seated"], dn("agenda"))

    await audit.observe(f"cn=board,{audit.SERVICES}")

    assert logged(fake) == [("member", "added", "seated", "agenda", False)]


async def test_an_event_naming_a_pattern_searches_for_it_as_written(fake, record) -> None:
    await audit.observe(f"cn=*,{audit.PROJECTS}")

    assert fake.filters == ["cn=\\2A"]


async def test_a_group_the_directory_does_not_write_is_left_out_of_a_read_again(fake, record) -> None:
    await audit.reread()
    fake.change(audit.PROJECTS, "podling", "member", [], dn("mentor"))

    await audit.reread()

    assert logged(fake) == []


async def test_a_group_of_that_name_under_another_parent_is_not_read(fake, record) -> None:
    fake.groups["ou=other,dc=apache,dc=org"] = {"arbustum": {"member": [dn("bt")], "owner": []}}

    assert await audit.observe("cn=arbustum,ou=other,dc=apache,dc=org") is False
    assert fake.filters == []


# --- the page the Secretary reads it on --------------------------------------------------------------


async def test_the_secretary_reads_the_audit_newest_first_and_the_unexpected_alone(authenticated_client) -> None:
    await directory_service.save_directory_audit(
        [
            DirectoryAudit(entry=audit.dn_of_service("board"), attribute="member", change="added", value="jorn"),
            DirectoryAudit(
                entry=audit.dn_of_service("pmc-chairs"),
                attribute="member",
                change="removed",
                value="bt",
                by="whimsy",
                unexpected=True,
            ),
        ]
    )
    secretary = await authenticated_client("dle", roles="secretary")

    every = await (await secretary.get("/api/directory/audit")).get_json()
    unexpected = await (await secretary.get("/api/directory/audit?unexpected=true")).get_json()

    assert [(row["entry"], row["change"], row["value"]) for row in every] == [
        (audit.dn_of_service("pmc-chairs"), "removed", "bt"),
        (audit.dn_of_service("board"), "added", "jorn"),
    ]
    assert [(row["value"], row["by"], row["unexpected"]) for row in unexpected] == [("bt", "whimsy", True)]


async def test_the_audit_and_the_comparison_are_nobody_elses(authenticated_client, director) -> None:
    director = await authenticated_client("jorn", roles="director")

    assert (await director.get("/api/directory/audit")).status_code == 403
    assert (await director.get("/api/directory/comparison")).status_code == 403


async def test_the_comparison_says_when_it_ran_and_what_it_found(authenticated_client, monkeypatch) -> None:
    monkeypatch.setattr(drift._STATUS, "last", None)
    monkeypatch.setattr(drift._STATUS, "failed", None)
    secretary = await authenticated_client("dle", roles="secretary")
    assert await (await secretary.get("/api/directory/comparison")).get_json() == {
        "configured": False,
        "checkedAt": None,
        "differences": [],
        "failedAt": None,
        "failure": None,
    }, "not run since the directory started, which has no LDAP here"

    checked = datetime.datetime(2025, 6, 18, 3, 45, tzinfo=datetime.UTC)
    monkeypatch.setattr(drift._STATUS, "last", drift.Drift(checked, ["cn=board,...: missing jorn"]))

    assert await (await secretary.get("/api/directory/comparison")).get_json() == {
        "configured": False,
        "checkedAt": "2025-06-18T03:45:00+00:00",
        "differences": ["cn=board,...: missing jorn"],
        "failedAt": None,
        "failure": None,
    }


async def test_a_comparison_that_fails_says_so_beside_the_last_that_ran(fake, record, monkeypatch) -> None:
    """Or the last answer reads as current: "LDAP holds what the roster says", a week after it last did."""
    checked = datetime.datetime(2025, 6, 18, 3, 45, tzinfo=datetime.UTC)
    monkeypatch.setattr(drift._STATUS, "last", drift.Drift(checked, []))
    monkeypatch.setattr(drift._STATUS, "failed", None)

    async def unreachable() -> dict:
        raise ConnectionError("ldap.apache.org did not answer")

    monkeypatch.setattr(audit, "read_owned", unreachable)

    with pytest.raises(ConnectionError):
        await drift.compare()

    failed = drift.last_failure()
    assert failed is not None and failed.why == "ConnectionError: ldap.apache.org did not answer"
    assert drift.last_drift() == drift.Drift(checked, []), "the last answer is kept, and said to be the last"


async def test_an_admin_reads_the_audit_and_the_comparison(authenticated_client) -> None:
    admin = await authenticated_client("halldor", roles="admin")

    assert (await admin.get("/api/directory/audit")).status_code == 200
    assert (await admin.get("/api/directory/comparison")).status_code == 200


# --- settling what was changed round the roster --------------------------------------------------------


class _Group:
    """A group as LDAP holds it, which records the write the directory makes to it."""

    def __init__(self, members: list[str]) -> None:
        self.member_uids = list(members)
        self.written: list[list[str]] = []

    def add_member(self, uid: str) -> None:
        self.member_uids.append(uid)

    def remove_member(self, uid: str) -> None:
        self.member_uids.remove(uid)

    async def modify(self, _conn: Any) -> None:
        self.written.append(list(self.member_uids))


async def _unexpected(**row: Any) -> int:
    saved = DirectoryAudit(entry=audit.dn_of_service("pmc-chairs"), attribute="member", unexpected=True, **row)
    await directory_service.save_directory_audit([saved])
    [newest] = await directory_service.get_directory_audit(1)
    return newest.id or 0


@pytest.fixture
def chairs(monkeypatch) -> _Group:
    """cn=pmc-chairs, holding whom it holds after somebody added sneaky to it round the roster."""
    group = _Group(["bt", "sneaky"])

    class _NoConnection:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc_info: Any) -> bool:
            return False

    async def find_one(filter_exp: str, _conn: Any) -> _Group | None:
        return group if filter_exp == "cn=pmc-chairs" else None

    monkeypatch.setattr(ldap, "connect", _NoConnection)
    monkeypatch.setattr(ldap.Service, "find_one", find_one)
    return group


async def test_the_secretary_puts_ldap_back_and_the_change_is_settled_undone(authenticated_client, chairs) -> None:
    row_id = await _unexpected(change="added", value="sneaky", by="whimsy")
    secretary = await authenticated_client("dle", roles="secretary")

    undone = await secretary.post(f"/api/directory/audit/{row_id}/undo")

    assert undone.status_code == 200
    assert chairs.written == [["bt"]], "the directory wrote the group without the member added round it"
    [own, settled] = await directory_service.get_directory_audit(2)
    assert (own.change, own.value, own.by) == ("removed", "sneaky", audit.BY_DIRECTORY)
    assert (settled.id, settled.settled_how, settled.settled_by) == (row_id, "undone", "dle")
    assert await (await secretary.get("/api/directory/audit?unexpected=true")).get_json() == []
    assert (await secretary.post(f"/api/directory/audit/{row_id}/undo")).status_code == 409, "settled once"


async def test_the_secretary_keeps_a_change_and_ldap_is_not_touched(authenticated_client, chairs) -> None:
    row_id = await _unexpected(change="added", value="sneaky", by="whimsy")
    secretary = await authenticated_client("dle", roles="secretary")

    kept = await secretary.post(f"/api/directory/audit/{row_id}/keep")

    assert (kept.status_code, (await kept.get_json())["settledHow"]) == (200, "kept")
    assert chairs.written == []
    assert await (await secretary.get("/api/directory/audit?unexpected=true")).get_json() == []


async def test_what_cannot_be_put_back_or_is_no_change_round_the_roster_is_refused(
    authenticated_client, chairs, director
) -> None:
    named = await _unexpected(change="changed", value="x")
    await directory_service.save_directory_audit(
        [DirectoryAudit(entry=audit.dn_of_service("board"), attribute="member", change="added", value="jorn")]
    )
    [own] = await directory_service.get_directory_audit(1)
    secretary = await authenticated_client("dle", roles="secretary")
    director = await authenticated_client("jorn", roles="director")

    assert (await secretary.post(f"/api/directory/audit/{own.id}/keep")).status_code == 409, "not unexpected"
    assert (await secretary.post("/api/directory/audit/999999/keep")).status_code == 404
    assert (await director.post(f"/api/directory/audit/{named}/keep")).status_code == 403
    assert chairs.written == []


async def test_undo_is_refused_where_the_roster_holds_the_group_as_the_change_left_it(
    authenticated_client, chairs, record
) -> None:
    """Its next write would take the undo back: bt chairs Arbustum, and jorn chairs nothing."""
    chairs.member_uids = ["sneaky"]
    added_chair = await _unexpected(change="added", value="bt", by="whimsy")
    removed_nobody = await _unexpected(change="removed", value="jorn", by="whimsy")
    secretary = await authenticated_client("dle", roles="secretary")

    refused = [await secretary.post(f"/api/directory/audit/{row}/undo") for row in (added_chair, removed_nobody)]

    assert [r.status_code for r in refused] == [409, 409]
    assert "the roster has bt there" in await refused[0].get_data(as_text=True)
    assert chairs.written == []
    assert len(await (await secretary.get("/api/directory/audit?unexpected=true")).get_json()) == 2


async def test_undo_puts_back_a_chair_somebody_took_off(authenticated_client, chairs, record) -> None:
    chairs.member_uids = ["sneaky"]
    row_id = await _unexpected(change="removed", value="bt", by="whimsy")
    secretary = await authenticated_client("dle", roles="secretary")

    assert (await secretary.post(f"/api/directory/audit/{row_id}/undo")).status_code == 200
    assert chairs.written == [["sneaky", "bt"]]


async def test_undo_takes_off_a_chair_whose_pmc_has_ended(authenticated_client, chairs, record, roster_fake) -> None:
    """An ended PMC's chair is no chair the roster's next write keeps in cn=pmc-chairs."""
    record["gallet"] = Body(id="gallet", kind=Kind.PMC, name="Gallet", chair="gone", retired="2025-07-16")
    served(roster_fake, record)
    chairs.member_uids = ["bt", "gone"]
    row_id = await _unexpected(change="added", value="gone", by="whimsy")
    secretary = await authenticated_client("dle", roles="secretary")

    assert (await secretary.post(f"/api/directory/audit/{row_id}/undo")).status_code == 200
    assert chairs.written == [["bt"]]


async def test_undo_puts_back_an_owner_on_a_group_left_with_none(authenticated_client, record, monkeypatch) -> None:
    """bonsai has no attribute at all for a group's last owner taken off, rather than an empty one."""
    entry = bonsai.LDAPEntry(dns.dn_of_project("arbustum"))
    entry["member"] = [dn("bt")]
    project = ldap.Project(ldap_entry=entry)
    written: list[list[str]] = []

    async def find_one(filter_exp: str, _conn: Any) -> ldap.Project | None:
        return project if filter_exp == "cn=arbustum" else None

    async def modify(self: ldap.Project, _conn: Any) -> None:
        written.append(self.owner_uids)

    monkeypatch.setattr(ldap, "connect", lambda: FakeConnection(FakeLDAP()))
    monkeypatch.setattr(ldap.Project, "find_one", find_one)
    monkeypatch.setattr(ldap.Project, "modify", modify)
    saved = DirectoryAudit(
        entry=dns.dn_of_project("arbustum"), attribute="owner", change="removed", value="bt", unexpected=True
    )
    await directory_service.save_directory_audit([saved])
    [row] = await directory_service.get_directory_audit(1)
    secretary = await authenticated_client("dle", roles="secretary")

    undone = await secretary.post(f"/api/directory/audit/{row.id}/undo")

    assert undone.status_code == 200, await undone.get_data(as_text=True)
    assert written == [["bt"]]


async def test_a_failed_ldap_write_settles_nothing_and_says_so(authenticated_client, chairs, monkeypatch) -> None:
    row_id = await _unexpected(change="added", value="sneaky", by="whimsy")
    secretary = await authenticated_client("dle", roles="secretary")

    async def refuse(_conn: Any) -> None:
        raise RuntimeError("server down")

    monkeypatch.setattr(chairs, "modify", refuse)
    failed = await secretary.post(f"/api/directory/audit/{row_id}/undo")

    assert failed.status_code == 503
    assert "LDAP could not be written" in await failed.get_data(as_text=True)
    [still] = await (await secretary.get("/api/directory/audit?unexpected=true")).get_json()
    assert (still["id"], still["settledHow"]) == (row_id, None)


async def test_ldap_put_back_and_not_marked_says_ldap_was_written(authenticated_client, chairs, monkeypatch) -> None:
    row_id = await _unexpected(change="added", value="sneaky", by="whimsy")
    secretary = await authenticated_client("dle", roles="secretary")

    async def locked(_row: Any) -> bool:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(directory_service, "save_directory_audit_settlement", locked)
    failed = await secretary.post(f"/api/directory/audit/{row_id}/undo")

    assert failed.status_code == 500
    assert "LDAP was put back" in await failed.get_data(as_text=True)
    assert chairs.written == [["bt"]]


async def test_a_row_is_settled_once_however_many_ask_at_once(running_app, chairs) -> None:
    row_id = await _unexpected(change="added", value="sneaky", by="whimsy")

    settled = await asyncio.gather(
        settle.undo(row_id, "dle"), settle.keep(row_id, "jim"), settle.undo(row_id, "kurt"), return_exceptions=True
    )

    assert [type(s).__name__ for s in settled] == ["DirectoryAudit", "NotSettleableError", "NotSettleableError"]
    assert chairs.written == [["bt"]]


async def test_an_id_past_what_the_store_holds_is_no_row(authenticated_client) -> None:
    secretary = await authenticated_client("dle", roles="secretary")

    assert (await secretary.post(f"/api/directory/audit/{2**70}/keep")).status_code == 404


# --- the review of #1026 ----------------------------------------------------------------------------------


@pytest.fixture
def groups(monkeypatch) -> dict[str, _Group]:
    """cn=arbustum and cn=board as LDAP holds them, each recording the writes made to it."""
    held = {"cn=arbustum": _Group(["bt", "rwest", "newbie"]), "cn=board": _Group(["director"])}

    class _NoConnection:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc_info: Any) -> bool:
            return False

    async def find_one(filter_exp: str, _conn: Any) -> _Group | None:
        return held.get(filter_exp)

    monkeypatch.setattr(ldap, "connect", _NoConnection)
    monkeypatch.setattr(ldap.Service, "find_one", find_one)
    monkeypatch.setattr(ldap.Project, "find_one", find_one)
    return held


async def _round_the_roster(entry: str, change: str, value: str) -> int:
    await directory_service.save_directory_audit(
        [DirectoryAudit(entry=entry, attribute="member", change=change, value=value, by="whimsy", unexpected=True)]
    )
    [newest] = await directory_service.get_directory_audit(1)
    return newest.id or 0


async def test_an_undo_of_a_change_a_later_one_overtook_is_refused(authenticated_client, groups, record) -> None:
    """newbie added, removed, added again round the roster: with the last undone, undoing the middle one
    would put newbie back, and the page would still say the last was undone. The roster says nothing of
    who else may be a member of a project's group, so only the order can say so."""
    arbustum = dns.dn_of_project("arbustum")
    await _round_the_roster(arbustum, "added", "newbie")
    middle = await _round_the_roster(arbustum, "removed", "newbie")
    last = await _round_the_roster(arbustum, "added", "newbie")
    secretary = await authenticated_client("dle", roles="secretary")

    assert (await secretary.post(f"/api/directory/audit/{last}/undo")).status_code == 200
    refused = await secretary.post(f"/api/directory/audit/{middle}/undo")

    assert refused.status_code == 409
    assert "settle the later change" in await refused.get_data(as_text=True)
    assert groups["cn=arbustum"].written == [["bt", "rwest"]], "newbie was put back"


async def test_nobody_but_the_secretary_or_an_admin_undoes_a_change(
    authenticated_client, groups, record, director
) -> None:
    row = await _round_the_roster(dns.dn_of_project("arbustum"), "added", "newbie")
    director = await authenticated_client("jorn", roles="director")

    assert (await director.post(f"/api/directory/audit/{row}/undo")).status_code == 403
    assert groups["cn=arbustum"].written == []


async def test_undo_is_refused_where_the_roster_keeps_the_person_in_a_project_or_on_the_board(
    authenticated_client, groups, record
) -> None:
    """bt is on Arbustum's PMC, and so a member of its group; jorn is no director."""
    member = await _round_the_roster(dns.dn_of_project("arbustum"), "added", "bt")
    director = await _round_the_roster(audit.dn_of_service("board"), "removed", "jorn")
    secretary = await authenticated_client("dle", roles="secretary")

    refused = [await secretary.post(f"/api/directory/audit/{row}/undo") for row in (member, director)]

    assert [r.status_code for r in refused] == [409, 409]
    assert (groups["cn=arbustum"].written, groups["cn=board"].written) == ([], [])


async def test_with_no_board_in_the_roster_an_undo_on_cn_board_is_not_refused(
    authenticated_client, groups, record, roster_fake
) -> None:
    """As the daily comparison says nothing of cn=board without one."""
    del record["board"]
    served(roster_fake, record)
    row = await _round_the_roster(audit.dn_of_service("board"), "removed", "jorn")
    secretary = await authenticated_client("dle", roles="secretary")

    assert (await secretary.post(f"/api/directory/audit/{row}/undo")).status_code == 200
    assert groups["cn=board"].written == [["director", "jorn"]]


async def test_a_settlement_is_saved_once_and_the_first_stands(running_app) -> None:
    async with running_app.app_context():
        row_id = await _round_the_roster(dns.dn_of_project("arbustum"), "added", "newbie")
        row = await directory_service.get_directory_audit_row(row_id)
        assert row is not None
        row.settled_how, row.settled_by, row.settled_at = "kept", "dle", datetime.datetime.now(datetime.UTC)
        first = await directory_service.save_directory_audit_settlement(row)
        row.settled_how, row.settled_by = "undone", "kurt"
        second = await directory_service.save_directory_audit_settlement(row)
        stored = await directory_service.get_directory_audit_row(row_id)

    assert (first, second) == (True, False)
    assert stored is not None and (stored.settled_how, stored.settled_by) == ("kept", "dle")


async def test_a_roster_that_refuses_to_be_read_settles_nothing_and_says_so(
    authenticated_client, groups, roster_fake
) -> None:
    """A refusal is no roster to ask again, so the undo answers as for any other failure."""
    roster_fake.answer("record", 403, "database is locked")
    row = await _round_the_roster(dns.dn_of_project("arbustum"), "added", "newbie")
    secretary = await authenticated_client("dle", roles="secretary")

    failed = await secretary.post(f"/api/directory/audit/{row}/undo")

    assert failed.status_code == 500
    said = await failed.get_data(as_text=True)
    assert "nothing was settled, and LDAP was not touched" in said
    assert "database is locked" not in said, "what the roster said is for the log, not the caller"


async def test_a_change_made_while_an_undo_writes_is_logged_as_somebody_elses(
    authenticated_client, groups, record, roster_fake
) -> None:
    """As the roster's own writes are read back: its event, read later, names the directory."""
    del record["board"]
    served(roster_fake, record)
    board = groups["cn=board"]

    async def modify(_conn: Any) -> None:
        board.written.append(list(board.member_uids))
        groups["cn=board"] = _Group([*board.member_uids, "sneaky"])

    board.modify = modify  # type: ignore[method-assign]
    row = await _round_the_roster(audit.dn_of_service("board"), "removed", "jorn")
    secretary = await authenticated_client("dle", roles="secretary")

    assert (await secretary.post(f"/api/directory/audit/{row}/undo")).status_code == 200
    logged = [(r.value, r.by, r.unexpected) for r in await directory_service.get_directory_audit(3) if r.id != row]
    assert ("sneaky", None, True) in logged
    assert ("jorn", audit.BY_DIRECTORY, False) in logged


async def test_a_later_change_the_directory_made_itself_does_not_refuse_an_undo(
    authenticated_client, groups, record
) -> None:
    """Only a later change made round the roster is one to settle first."""
    arbustum = dns.dn_of_project("arbustum")
    row = await _round_the_roster(arbustum, "added", "newbie")
    await directory_service.save_directory_audit(
        [DirectoryAudit(entry=arbustum, attribute="member", change="added", value="newbie", by=audit.BY_DIRECTORY)]
    )
    secretary = await authenticated_client("dle", roles="secretary")

    assert (await secretary.post(f"/api/directory/audit/{row}/undo")).status_code == 200
