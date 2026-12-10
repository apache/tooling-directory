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

"""What LDAP says of itself that does not hold together (`app.directory.consistency`): project groups
with no body, the committers group, and banned accounts - each against fake groups and accounts - and
the route that serves the last answer.
"""

from __future__ import annotations

import dataclasses
import datetime
import re
from typing import TYPE_CHECKING, Any

import bonsai
import pytest

from app import config
from app.directory import audit, consistency, dns, drift, ldap, people
from app.roster.client import Body, Former, Kind, Membership, Podling
from tests.fakes.cases import holding, ldap_at

if TYPE_CHECKING:
    from collections.abc import Iterable

    from tests.fakes.roster import RosterFake

PEOPLE = "ou=people,dc=apache,dc=org"


def dn(uid: str) -> str:
    return f"uid={uid},{PEOPLE}"


def project(cn: str, members: Iterable[str] = (), owners: Iterable[str] = ()) -> tuple[str, audit.Group]:
    return dns.dn_of_project(cn), audit.Group(members=frozenset(members), owners=frozenset(owners))


def podling(id_: str, status: str, name: str | None = None, aliases: tuple[str, ...] = ()) -> Podling:
    return Podling(id=id_, name=name or id_.title(), description="", status=status, aliases=aliases)


def held(
    projects: dict[str, audit.Group] | None = None,
    committers: Iterable[str] = (),
    role: Iterable[str] | None = None,
    accounts: Iterable[consistency.Account] = (),
    services: dict[str, audit.Group] | None = None,
) -> consistency.Read:
    return consistency.Read(
        projects=projects or {},
        services=services or {},
        committers=frozenset(committers),
        role_committers=frozenset(role) if role is not None else None,
        accounts={account.uid: account for account in accounts},
    )


BASH = "/bin/bash"


def account(uid: str, banned_as: str | None = None, login: str | None = BASH) -> consistency.Account:
    return consistency.Account(uid, banned_as, login)


# --- project groups with no body ----------------------------------------------------------------


@pytest.fixture
def bodies() -> dict[str, Body]:
    return {
        "arbustum": Body(
            id="arbustum",
            kind=Kind.PMC,
            name="Arbustum",
            pmc=(Membership(uid="bt"),),
            former=(Former(id="oldname", name="Oldname"),),
        ),
        "quietude": Body(id="quietude", kind=Kind.BOARD_COMMITTEE, name="Quietude"),
        "gone": Body(id="gone", kind=Kind.PMC, name="Gone", retired="2020-01-01"),
        "folded": Body(id="folded", kind=Kind.PMC, name="Folded", retired="2021-05-19", merged_into="arbustum"),
        "faded": Body(id="faded", kind=Kind.PMC, name="Faded", retired="2023-02-15"),
        # two ended bodies with one group between them: Twice's own, and the name Again had before it
        "again": Body(
            id="again", kind=Kind.PMC, name="Again", retired="2022-03-16", former=(Former(id="twice", name="Twice"),)
        ),
        "twice": Body(id="twice", kind=Kind.PMC, name="Twice", retired="2019-07-17"),
    }


REGISTER = [
    podling("sprout", "current"),
    podling("grown", "graduated"),
    podling("wilted", "retired"),
    podling("newname", "current", "Newname", aliases=("oldpod",)),
    podling("faded", "graduated"),
]


def test_a_group_no_current_body_or_incubating_podling_holds_is_reported_with_what_it_was(bodies) -> None:
    groups = [
        "arbustum",
        "oldname",
        "quietude",
        "sprout",
        "newname",
        "gone",
        "folded",
        "faded",
        "grown",
        "wilted",
        "oldpod",
        "mystery",
        "twice",
    ]

    found = consistency.without_a_body(bodies, REGISTER, [dns.dn_of_project(cn) for cn in groups])

    assert found == [
        consistency.NoBody("faded", "ended", "Faded"),
        consistency.NoBody("folded", "merged", "Folded", "arbustum"),
        consistency.NoBody("gone", "ended", "Gone"),
        consistency.NoBody("grown", "graduated", "Grown"),
        consistency.NoBody("mystery", "unknown"),
        consistency.NoBody("oldpod", "renamed", None, "Newname"),
        consistency.NoBody("twice", "ended", "Again"),
        consistency.NoBody("wilted", "retired", "Wilted"),
    ], "a current body's group under any name it had, and an incubating podling's, are not reported"


# --- the committers group ------------------------------------------------------------------------


def test_the_committers_group_is_held_against_the_project_groups_the_accounts_and_the_role_group() -> None:
    read = held(
        projects=dict([project("arbustum", {"bt", "rwest", "stranger"}, {"bt", "ownerx"}), project("whole", {"bt"})]),
        committers={"bt", "rwest", "unixer", "ghost"},
        role={"bt", "rwest", "roleonly"},
        accounts=[
            account("bt"),
            account("rwest"),
            account("unixer"),
            account("stranger"),
            account("loner"),
            account("shut", login="/usr/sbin/nologin"),
        ],
    )

    found = consistency.report({}, [], read)

    assert found.outside == [consistency.Outside("arbustum", ["ownerx", "stranger"])]
    assert found.not_committers == ["loner", "stranger"], "a closed account is not expected to be a committer"
    assert found.no_account == ["ghost"]
    assert (found.role_group, found.role_only, found.unix_only) == (True, ["roleonly"], ["unixer"]), (
        "a committer with no account is said once, under no_account"
    )


def test_without_a_role_group_the_two_committers_groups_are_not_compared() -> None:
    found = consistency.report({}, [], held(committers={"bt"}, accounts=[account("bt")]))

    assert (found.role_group, found.role_only, found.unix_only) == (False, [], [])


# --- banned accounts ----------------------------------------------------------------------------


def test_a_banned_account_is_reported_where_its_locks_disagree_or_it_is_still_in_a_group() -> None:
    read = held(
        projects=dict([project("arbustum", {"lingering", "ordinary", "unbarred"}, {"lingering"})]),
        services={audit.dn_of_service("board"): audit.Group(members=frozenset({"shut"}))},
        committers={"lingering", "ordinary", "unbarred"},
        role={"lingering"},
        accounts=[
            account("agreed", "yes", "/usr/bin/false"),
            account("unlocked", "yes", BASH),
            account("shut", None, "/usr/sbin/nologin"),
            account("noshell", None, None),
            account("lingering", "yes", "/usr/bin/false"),
            account("typo", "true", "/usr/bin/false"),
            account("unbarred", "true", BASH),
            account("ordinary"),
        ],
    )

    found = consistency.report({}, [], read)

    assert [(c.uid, c.banned, c.no_login, c.groups) for c in found.closed] == [
        ("lingering", True, True, ["arbustum", "arbustum (owner)", "committers", "committers (role)"]),
        ("noshell", False, True, []),
        ("shut", False, True, ["board"]),
        ("typo", False, True, []),
        ("unbarred", False, False, []),
        ("unlocked", True, False, []),
    ], "banned and shut out alike, in no group, is as it should be"
    assert found.closed_count == 6, "an asf-banned that bans nothing on an open account is not counted closed"


# --- reading LDAP --------------------------------------------------------------------------------


class FakeConnection:
    """Entries by search base, in the shape bonsai answers them; a base absent is no such entry. A filter
    that names groups by cn keeps only those, as LDAP would; any other filter matches every entry."""

    def __init__(self, entries: dict[str, list[dict[str, list[str]]]]) -> None:
        self.entries = entries
        self.asked: list[tuple[str, list[str]]] = []

    async def search(self, base: str, filter_exp: str, attrlist: list[str]) -> list[dict[str, list[str]]]:
        self.asked.append((base, attrlist))
        if base not in self.entries:
            raise bonsai.NoSuchObjectError(base)
        named = {cn.lower() for cn in re.findall(r"\(cn=([^)*]+)\)", filter_exp)}
        return [entry for entry in self.entries[base] if not named or entry["cn"][0].lower() in named]

    async def __aenter__(self) -> FakeConnection:
        return self

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False


LDAP_ENTRIES = {
    audit.PROJECTS: [{"cn": ["Arbustum"], "member": [dn("bt"), dn("rwest")], "owner": [dn("bt")]}],
    audit.SERVICES: [
        {"cn": ["board"], "member": [dn("jorn")]},
        {"cn": ["infrastructure-root"], "member": [dn("gone")]},
    ],
    consistency.COMMITTERS: [{"memberUid": ["bt", "rwest"]}],
    consistency.ROLE_COMMITTERS: [{"member": [dn("bt")]}],
    PEOPLE: [
        {"uid": ["bt"], "loginShell": [BASH]},
        {"uid": ["gone"], "asf-banned": ["yes"], "loginShell": ["/usr/bin/false"]},
    ],
}


async def test_ldap_is_read_for_the_groups_the_committers_and_each_accounts_locks(monkeypatch) -> None:
    conn = FakeConnection(LDAP_ENTRIES)
    monkeypatch.setattr(ldap, "connect", lambda: conn)

    read = await consistency.read()

    assert read.projects == {
        dns.dn_of_project("arbustum"): audit.Group(members=frozenset({"bt", "rwest"}), owners=frozenset({"bt"}))
    }
    assert read.services == {audit.dn_of_service("board"): audit.Group(members=frozenset({"jorn"}))}, (
        "of the service groups, only cn=pmc-chairs and cn=board are read"
    )
    assert (read.committers, read.role_committers) == (frozenset({"bt", "rwest"}), frozenset({"bt"}))
    assert read.accounts == {
        "bt": consistency.Account("bt", None, BASH),
        "gone": consistency.Account("gone", "yes", "/usr/bin/false"),
    }
    assert (PEOPLE, ["uid", "asf-banned", "loginShell"]) in conn.asked
    assert ldap.People.attributes() == ["cn", "uid", "mail", "createTimestamp"], (
        "the check reads asf-banned and loginShell with a search of its own, not the one the people are read with"
    )


async def test_a_role_group_gone_is_none_and_a_committers_group_gone_is_a_failure(monkeypatch) -> None:
    entries = {base: found for base, found in LDAP_ENTRIES.items() if base != consistency.ROLE_COMMITTERS}
    monkeypatch.setattr(ldap, "connect", lambda: FakeConnection(entries))

    assert (await consistency.read()).role_committers is None

    del entries[consistency.COMMITTERS]
    with pytest.raises(LookupError, match="cn=committers"):
        await consistency.read()


# --- in the daily run ------------------------------------------------------------------------------


@pytest.fixture
# `app`: the roster's client reads where the roster is from its configuration (`service_http.remote`)
def daily(app, roster_fake, monkeypatch) -> RosterFake:
    """The daily run over a record of one PMC and the Incubator's register, as the roster answers them over HTTP, its
    group as the record says, and LDAP's other groups and accounts as `consistency.read` would answer them."""
    roster_fake.body({"id": "arbustum", "kind": "pmc", "name": "Arbustum", "pmc": [{"uid": "bt"}]})
    roster_fake.podlings = [{"id": "sprout", "name": "Sprout", "status": "current"}]

    async def read_owned() -> dict[str, audit.Group]:
        return {dns.dn_of_project("arbustum"): audit.Group(members=frozenset({"bt"}), owners=frozenset({"bt"}))}

    async def read() -> consistency.Read:
        return held(projects=dict([project("arbustum", {"bt"}), project("mystery")]), committers={"bt"})

    monkeypatch.setattr(audit, "read_owned", read_owned)
    monkeypatch.setattr(consistency, "read", read)
    for name in ("last", "failed", "report", "report_failed"):
        monkeypatch.setattr(drift._STATUS, name, None)
    return roster_fake


async def test_the_daily_comparison_keeps_the_report_beside_it(daily) -> None:
    compared = await drift.compare()

    report = drift.last_report()
    assert drift.last_drift() is compared
    assert report is not None and report.no_body == [consistency.NoBody("mystery", "unknown")]
    assert drift.last_report_failure() is None
    assert daily.asked == ["GET /api/roster/record?documents=true", "GET /api/roster/podlings"]


async def test_a_report_that_cannot_be_had_says_why_and_leaves_the_comparison_standing(daily) -> None:
    await drift.compare()
    last = drift.last_report()
    daily.podlings_unreadable("unreadable")

    compared = await drift.compare()

    failed = drift.last_report_failure()
    assert failed is not None and failed.why == "LookupError: the Incubator's podlings could not be read"
    assert drift.last_report() is last, "the last report is kept, and said to be the last"
    assert drift.last_drift() is compared and drift.last_failure() is None


async def test_a_comparison_that_fails_says_the_report_is_the_last_too(daily, monkeypatch) -> None:
    await drift.compare()
    last = drift.last_report()

    async def read_owned() -> dict[str, audit.Group]:
        raise ConnectionError("ldap.apache.org did not answer")

    monkeypatch.setattr(audit, "read_owned", read_owned)
    with pytest.raises(ConnectionError):
        await drift.compare()

    failed = drift.last_report_failure()
    assert failed is not None, "a report the run never reached is not shown as current"
    assert failed.why == "the comparison before it failed, ConnectionError: ldap.apache.org did not answer"
    assert drift.last_report() is last


# --- the route ------------------------------------------------------------------------------------


@pytest.fixture
def holders(monkeypatch) -> None:
    """The roles the API's routes ask the directory for (`app.directory.roles`): dle a Secretary, halldor an admin."""
    holding(monkeypatch, admins=("halldor",), secretaries=("dle",))


async def test_the_report_is_the_secretarys_and_an_admins_and_nobody_elses(
    authenticated_client, holders, monkeypatch
) -> None:
    # jorn has an account, so his refusal is for the role he does not hold, not for a uid nobody knows
    ldap_at(monkeypatch, {"jorn": {}, "dle": {}, "halldor": {}})
    await people.refresh()
    chair = await authenticated_client("jorn")
    secretary = await authenticated_client("dle")
    admin = await authenticated_client("halldor")

    assert (await chair.get("/api/directory/consistency")).status_code == 403
    assert (await secretary.get("/api/directory/consistency")).status_code == 200
    assert (await admin.get("/api/directory/consistency")).status_code == 200


async def test_the_report_says_when_it_ran_and_what_it_found(authenticated_client, holders, monkeypatch) -> None:
    monkeypatch.setattr(drift._STATUS, "report", None)
    monkeypatch.setattr(drift._STATUS, "report_failed", None)
    secretary = await authenticated_client("dle")
    assert await (await secretary.get("/api/directory/consistency")).get_json() == {
        "configured": False,
        "report": None,
        "failedAt": None,
        "failure": None,
    }, "not run since the directory started, which has no LDAP here"

    read = held(
        projects=dict([project("arbustum", {"bt", "stranger"})]),
        committers={"bt"},
        accounts=[account("bt"), account("gone", "yes", BASH)],
    )
    report = consistency.report({}, [], read)
    checked = datetime.datetime(2025, 6, 18, 3, 45, tzinfo=datetime.UTC)
    monkeypatch.setattr(drift._STATUS, "report", dataclasses.replace(report, checked_at=checked))
    monkeypatch.setattr(config.get(), "ldap", config.LDAPConfig(uri="ldap://example.invalid", binddn="", bindpw=""))

    assert await (await secretary.get("/api/directory/consistency")).get_json() == {
        "configured": True,
        "report": {
            "checkedAt": "2025-06-18T03:45:00+00:00",
            "noBody": [{"group": "arbustum", "was": "unknown", "name": None, "now": None}],
            "outside": [{"group": "arbustum", "uids": ["stranger"]}],
            "notCommitters": [],
            "noAccount": [],
            "roleGroup": False,
            "roleOnly": [],
            "unixOnly": [],
            "closed": [
                {"uid": "gone", "bannedAs": "yes", "shell": BASH, "banned": True, "noLogin": False, "groups": []}
            ],
            "closedCount": 1,
        },
        "failedAt": None,
        "failure": None,
    }
