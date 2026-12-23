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

"""The directory service: the roster's changes, carried into LDAP.

Two layers, tested apart. `write.carry_out` is tested against a fake directory, one change at a time.
`catch_up` is tested on the roster's change log, with the write stood in for, because what it answers
for is which changes are carried out and in what order - not what LDAP is told. Both read the roster
as the directory does in production, over HTTP from the fake roster (`roster_fake`).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

import pytest

from app import config, directory
from app.directory import audit, dns, ldap, write
from app.directory import service as directory_service
from app.directory.tables import DirectoryAudit, RosterCursor
from app.roster import client as roster_client
from app.roster.record import Body, Former, Kind, Membership, What
from tests.fakes.cases import NOW

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from tests.fakes.roster import RosterFake

# --- writing LDAP -------------------------------------------------------------------------------


class FakeGroup:
    """A stand-in for an `ldap.Service` or `ldap.Project`: what it holds, and what is asked of it."""

    def __init__(self, member_uids: list[str], owner_uids: list[str] | None = None) -> None:
        self.member_uids = list(member_uids)
        self.owner_uids = list(owner_uids or [])
        self.owners_set: list[str] | None = None
        self.modified = 0

    def add_member(self, uid: str) -> None:
        self.member_uids.append(uid)

    def remove_member(self, uid: str) -> None:
        self.member_uids.remove(uid)

    def add_owner(self, uid: str) -> None:
        self.owner_uids.append(uid)

    def remove_owner(self, uid: str) -> None:
        self.owner_uids.remove(uid)

    def set_owners(self, uids: list[str]) -> None:
        self.owners_set = list(uids)
        self.owner_uids = list(uids)

    async def modify(self, conn: Any) -> None:
        self.modified += 1


class FakeConnect:
    async def __aenter__(self) -> str:
        return "connection"

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False


class FakeDirectory:
    def __init__(self) -> None:
        self.services = {
            "cn=pmc-chairs": FakeGroup(["bt", "zulalila", "gone"]),
            "cn=board": FakeGroup(["sitting", "gone"]),
        }
        self.projects: dict[str, FakeGroup] = {"cn=arbustum": FakeGroup(["bt", "committer"], ["bt"])}
        self.created: list[tuple[str, list[str]]] = []
        self.audit: list[DirectoryAudit] = []


@pytest.fixture
def fake_ldap(monkeypatch) -> FakeDirectory:
    fake = FakeDirectory()

    async def find_service(filter: str, conn: Any) -> FakeGroup | None:
        return fake.services.get(filter)

    async def find_project(filter: str, conn: Any) -> FakeGroup | None:
        return fake.projects.get(filter)

    async def add_project(cn: str, owner_uids: list[str], conn: Any) -> None:
        fake.created.append((cn, owner_uids))

    monkeypatch.setattr(ldap, "connect", lambda: FakeConnect())
    monkeypatch.setattr(ldap.Service, "find_one", find_service)
    monkeypatch.setattr(ldap.Project, "find_one", find_project)
    monkeypatch.setattr(ldap.Project, "add", add_project)

    async def save_audit(rows: list[DirectoryAudit], **_reading: object) -> None:
        fake.audit.extend(rows)

    monkeypatch.setattr(directory_service, "save_directory_audit", save_audit)
    audit.forget()
    return fake


class Record(dict[str, Body]):
    """The roster's record by id: what a test puts in it or takes out of it is what the roster's record route
    (`GET /api/roster/record`) answers next, which is where the directory reads it."""

    def __init__(self, roster_fake: RosterFake, bodies: dict[str, Body]) -> None:
        super().__init__()
        self._roster = roster_fake
        for body_id, body in bodies.items():
            self[body_id] = body

    def __setitem__(self, body_id: str, body: Body) -> None:
        super().__setitem__(body_id, body)
        self._roster.body(body.document())

    def __delitem__(self, body_id: str) -> None:
        super().__delitem__(body_id)
        del self._roster.bodies[body_id]

    def pop(self, body_id: str) -> Body:
        body = self[body_id]
        del self[body_id]
        return body


@pytest.fixture
# `app`: the roster's client reads where the roster is from its configuration (`service_http.remote`)
def record(app, roster_fake: RosterFake) -> Record:
    """The roster's record, as the directory reads it: PMCs and their chairs."""
    return Record(
        roster_fake,
        {
            "arbustum": Body(id="arbustum", kind=Kind.PMC, name="Arbustum", chair="bt", pmc=[Membership(uid="bt")]),
            "boyaux": Body(id="boyaux", kind=Kind.PMC, name="Boyau", chair="zulalila"),
            "kununu": Body(id="kununu", kind=Kind.PMC, name="Kununu", chair="notinavail"),
            "gallet": Body(id="gallet", kind=Kind.PMC, name="Gallet", chair="retiredchair", retired="2025-07-16"),
            "legal": Body(id="legal", kind=Kind.BOARD_COMMITTEE, name="Legal Affairs", chair="committeechair"),
        },
    )


def change(body: str, kind: Kind, what: What, uid: str | None = None, name: str | None = None) -> roster_client.Change:
    """One entry of the roster's change log, as the directory reads it (`roster_client.changes`)."""
    return roster_client.Change(
        id=1,
        body_id=body,
        body_kind=str(kind),
        body_name=name or body.title(),
        change=str(what),
        uid=uid,
        detail=None,
        source=None,
        by=None,
        publication=None,
        vote=None,
        at=NOW,
    )


async def test_a_pmc_established_is_a_group_with_its_pmc_as_owners(fake_ldap, record) -> None:
    record["flume"] = Body(id="flume", kind=Kind.PMC, name="Flume", chair="new", pmc=[Membership(uid="new")])

    await write.carry_out(change("flume", Kind.PMC, What.ESTABLISHED))

    assert fake_ldap.created == [("flume", ["new"])]
    assert "new" in fake_ldap.services["cn=pmc-chairs"].member_uids, "and its chair a chair"


async def test_a_pmc_established_whose_group_exists_is_squared_with_the_record(fake_ldap, record) -> None:
    await write.carry_out(change("arbustum", Kind.PMC, What.ESTABLISHED))

    assert fake_ldap.created == []
    assert fake_ldap.projects["cn=arbustum"].owners_set == ["bt"]


async def test_a_pmc_member_is_an_owner_and_a_member_and_stays_a_member_on_leaving(fake_ldap, record) -> None:
    """Leaving the PMC is not leaving the project: a former PMC member is a committer still."""
    group = fake_ldap.projects["cn=arbustum"]

    await write.carry_out(change("arbustum", Kind.PMC, What.JOINED, "newbie"))
    assert ("newbie" in group.owner_uids, "newbie" in group.member_uids) == (True, True)

    await write.carry_out(change("arbustum", Kind.PMC, What.LEFT, "newbie"))
    assert ("newbie" in group.owner_uids, "newbie" in group.member_uids) == (False, True)


async def test_each_write_is_logged_with_the_roster_change_it_carries_out(fake_ldap, record) -> None:
    await write.carry_out(change("arbustum", Kind.PMC, What.JOINED, "newbie"))
    await write.carry_out(change("arbustum", Kind.BOARD, What.JOINED, "seated"))

    arbustum, board = dns.dn_of_project("arbustum"), audit.dn_of_service("board")
    assert [(r.entry, r.attribute, r.change, r.value, r.by, r.roster_change) for r in fake_ldap.audit] == [
        (arbustum, "member", "added", "newbie", "directory", 1),
        (arbustum, "owner", "added", "newbie", "directory", 1),
        (board, "member", "added", "seated", "directory", 1),
    ]


async def test_a_pmc_created_is_logged_whole(fake_ldap, record) -> None:
    record["flume"] = Body(id="flume", kind=Kind.PMC, name="Flume", chair="new", pmc=[Membership(uid="new")])

    await write.carry_out(change("flume", Kind.PMC, What.ESTABLISHED))

    flume = dns.dn_of_project("flume")
    assert [(r.entry, r.attribute, r.value) for r in fake_ldap.audit if r.entry == flume] == [
        (flume, "member", "new"),
        (flume, "owner", "new"),
    ]


def _arbustum(*, pmc: dict[str, str | None], committers: dict[str, str | None]) -> Body:
    """Arbustum as the record has it after a change: each uid with the day it left, or None for current."""
    return Body(
        id="arbustum",
        kind=Kind.PMC,
        name="Arbustum",
        chair="bt",
        pmc=[Membership(uid=uid, joined="2025-01-01", left=left) for uid, left in pmc.items()],
        committers=[Membership(uid=uid, joined="2025-01-01", left=left) for uid, left in committers.items()],
    )


def _drift_of(record: Record, group: FakeGroup) -> list[str]:
    """What the daily comparison says of Arbustum's group, as the writes left it."""
    from app.directory import drift

    held = audit.Group(members=frozenset(group.member_uids), owners=frozenset(group.owner_uids))
    dn = dns.dn_of_project("arbustum")
    return [
        line
        for line in drift.differences(
            {body_id: roster_client.Body.model_validate(body.document()) for body_id, body in record.items()},
            {dn: held},
        )
        if line.startswith(dn)
    ]


async def test_a_pmc_member_who_leaves_the_committers_keeps_the_projects_membership(fake_ldap, record) -> None:
    """On the PMC, they are a member of the group still: the drift check expects every PMC member there."""
    group = fake_ldap.projects["cn=arbustum"] = FakeGroup(["bt", "kurt"], ["bt", "kurt"])
    record["arbustum"] = _arbustum(pmc={"bt": None, "kurt": None}, committers={"bt": None, "kurt": "2025-06-20"})

    await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_LEFT, "kurt"))

    assert ("kurt" in group.owner_uids, "kurt" in group.member_uids) == (True, True)
    assert _drift_of(record, group) == []


@pytest.mark.parametrize("order", [(What.LEFT, What.COMMITTER_LEFT), (What.COMMITTER_LEFT, What.LEFT)])
async def test_one_who_leaves_the_pmc_and_the_committers_leaves_the_group(fake_ldap, record, order) -> None:
    """Carried out in either order: each reads the record as it is after both."""
    group = fake_ldap.projects["cn=arbustum"] = FakeGroup(["bt", "kurt"], ["bt", "kurt"])
    record["arbustum"] = _arbustum(
        pmc={"bt": None, "kurt": "2025-06-20"}, committers={"bt": None, "kurt": "2025-06-20"}
    )

    for what in order:
        await write.carry_out(change("arbustum", Kind.PMC, what, "kurt"))

    assert ("kurt" in group.owner_uids, "kurt" in group.member_uids) == (False, False)
    assert _drift_of(record, group) == []


async def test_one_who_leaves_the_pmc_and_stays_a_committer_stays_a_member(fake_ldap, record) -> None:
    group = fake_ldap.projects["cn=arbustum"] = FakeGroup(["bt", "kurt"], ["bt", "kurt"])
    record["arbustum"] = _arbustum(pmc={"bt": None, "kurt": "2025-06-20"}, committers={"bt": None, "kurt": None})

    await write.carry_out(change("arbustum", Kind.PMC, What.LEFT, "kurt"))

    assert ("kurt" in group.owner_uids, "kurt" in group.member_uids) == (False, True)
    assert _drift_of(record, group) == []


async def test_a_committer_is_a_member(fake_ldap, record) -> None:
    group = fake_ldap.projects["cn=arbustum"]

    await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_JOINED, "coder"))
    assert "coder" in group.member_uids and "coder" not in group.owner_uids

    await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_LEFT, "committer"))
    assert "committer" not in group.member_uids


async def test_a_change_carried_out_again_changes_nothing_more(fake_ldap, record) -> None:
    """After a failure part way, a change is carried out again in full."""
    group = fake_ldap.projects["cn=arbustum"]

    for _ in range(2):
        await write.carry_out(change("arbustum", Kind.PMC, What.JOINED, "newbie"))
        await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_LEFT, "committer"))

    assert (group.owner_uids.count("newbie"), group.member_uids.count("newbie")) == (1, 1)
    assert "committer" not in group.member_uids


async def test_the_project_group_is_the_slug_of_the_pmcs_name(fake_ldap, record) -> None:
    """The record's own id is committee-info.yaml's key, which need not be the slug of the name the
    feed's actions use and LDAP is keyed by."""
    fake_ldap.projects["cn=boyau"] = FakeGroup([])

    await write.carry_out(change("boyaux", Kind.PMC, What.COMMITTER_JOINED, "coder", name="Boyau"))

    assert fake_ldap.projects["cn=boyau"].member_uids == ["coder"]


async def test_a_renamed_pmcs_group_is_found_under_the_name_it_had(fake_ldap, record) -> None:
    """LDAP's group is renamed by hand with the rest of the infrastructure rename, after the board
    renames the PMC - and a change made in between, logged under the old name or the new, still has to
    find it, or the directory stops for every PMC behind it."""
    record["treeish"] = record.pop("arbustum").model_copy(
        update={"id": "treeish", "name": "Treeish", "former": [Former(id="arbustum", name="Arbustum")]}
    )

    await write.carry_out(change("treeish", Kind.PMC, What.COMMITTER_JOINED, "coder", name="Treeish"))
    await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_JOINED, "other", name="Arbustum"))

    assert {"coder", "other"} <= set(fake_ldap.projects["cn=arbustum"].member_uids)


async def test_a_change_logged_before_the_rename_finds_the_group_infra_renamed(fake_ldap, record) -> None:
    """The other way round: a change logged under the old name, carried out after Infra renamed the
    group - the directory was behind, held up by an earlier failure. The group is under the PMC's name
    now, which the change never carried."""
    # an id that is not the slug of the name, as committee-info.yaml's key need not be: the group is the name's
    record["tree"] = record.pop("arbustum").model_copy(
        update={"id": "tree", "name": "Treeish", "former": [Former(id="arbustum", name="Arbustum")]}
    )
    fake_ldap.projects["cn=treeish"] = fake_ldap.projects.pop("cn=arbustum")

    await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_JOINED, "coder", name="Arbustum"))

    assert "coder" in fake_ldap.projects["cn=treeish"].member_uids


async def test_where_infra_copied_the_group_the_write_goes_where_the_comparison_looks(fake_ldap, record) -> None:
    """Both groups there, the old one about to go: the write lands in the one under the PMC's name now,
    which is the one the daily comparison reads, or it reports the PMC member missing from it."""
    from app.directory import drift

    record["treeish"] = record.pop("arbustum").model_copy(
        update={
            "id": "treeish",
            "name": "Treeish",
            "former": [Former(id="arbustum", name="Arbustum")],
            "pmc": [Membership(uid="bt"), Membership(uid="newbie")],
        }
    )
    old = fake_ldap.projects["cn=arbustum"]
    copy = fake_ldap.projects["cn=treeish"] = FakeGroup(list(old.member_uids), list(old.owner_uids))

    await write.carry_out(change("arbustum", Kind.PMC, What.JOINED, "newbie", name="Arbustum"))

    assert ("newbie" in copy.owner_uids, "newbie" in old.owner_uids) == (True, False)
    held = {
        dns.dn_of_project(cn): audit.Group(members=frozenset(g.member_uids), owners=frozenset(g.owner_uids))
        for cn, g in (("treeish", copy), ("arbustum", old))
    }
    bodies = {body_id: roster_client.Body.model_validate(body.document()) for body_id, body in record.items()}
    assert [line for line in drift.differences(bodies, held) if "treeish" in line] == []


async def test_a_pmc_established_before_the_rename_is_squared_in_the_renamed_group(fake_ldap, record) -> None:
    """Not a second group under the old name: the establishment found its group under the name it has now."""
    record["treeish"] = record.pop("arbustum").model_copy(
        update={"id": "treeish", "name": "Treeish", "former": [Former(id="arbustum", name="Arbustum")]}
    )
    fake_ldap.projects["cn=treeish"] = fake_ldap.projects.pop("cn=arbustum")

    await write.carry_out(change("arbustum", Kind.PMC, What.ESTABLISHED, name="Arbustum"))

    assert fake_ldap.created == []
    assert fake_ldap.projects["cn=treeish"].owners_set == ["bt"]


@pytest.fixture
def renamed_in_lookup():
    """The rename folded into name lookup, as the roster does when it loads (`names.fold_bodies`): from
    then on the name a body had looks up as the name it has now."""
    from app import aliases

    def fold(body_id: str, now: str, then: str) -> None:
        aliases.fold_previous_names([(body_id, now, then)])

    yield fold
    aliases.fold_previous_names([])


async def test_a_renamed_pmcs_group_is_found_under_the_slug_of_a_name_it_had(
    fake_ldap, record, renamed_in_lookup
) -> None:
    """Boyaux's group is cn=boyau, the slug of its name and not its id. Renamed, and with the group not
    yet renamed by Infra, a change under the new name finds it by the name it had - with the rename
    folded into name lookup, where "Boyau" looks up as Treeish."""
    record["treeish"] = record.pop("boyaux").model_copy(
        update={"id": "treeish", "name": "Treeish", "former": [Former(id="boyaux", name="Boyau")]}
    )
    renamed_in_lookup("treeish", "Treeish", "Boyau")
    fake_ldap.projects["cn=boyau"] = FakeGroup([])

    await write.carry_out(change("treeish", Kind.PMC, What.COMMITTER_JOINED, "coder", name="Treeish"))

    assert fake_ldap.projects["cn=boyau"].member_uids == ["coder"]


async def test_a_pmc_established_after_its_rename_has_a_new_group_named_for_its_name_now(fake_ldap, record) -> None:
    """Under the name now, which is where the daily comparison looks first, not the name the change was
    logged with."""
    record["treeish"] = record.pop("arbustum").model_copy(
        update={"id": "treeish", "name": "Treeish", "former": [Former(id="arbustum", name="Arbustum")]}
    )
    del fake_ldap.projects["cn=arbustum"]

    await write.carry_out(change("arbustum", Kind.PMC, What.ESTABLISHED, name="Arbustum"))

    assert fake_ldap.created == [("treeish", ["bt"])]


async def test_a_change_logged_under_a_pmcs_old_id_reads_the_renamed_body(fake_ldap, record) -> None:
    """A committer leaving, logged before the rename, keeps the group for one the renamed PMC has on it:
    not finding the body would read them as on neither list, and take them off."""
    group = fake_ldap.projects["cn=arbustum"] = FakeGroup(["bt", "kurt"], ["bt", "kurt"])
    del record["arbustum"]
    record["treeish"] = _arbustum(
        pmc={"bt": None, "kurt": None}, committers={"bt": None, "kurt": "2025-06-20"}
    ).model_copy(update={"id": "treeish", "name": "Treeish", "former": [Former(id="arbustum", name="Arbustum")]})

    await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_LEFT, "kurt", name="Arbustum"))

    assert "kurt" in group.member_uids


async def test_a_body_under_its_own_id_is_read_before_one_that_had_that_id(fake_ldap, record) -> None:
    """An id given up in a rename and taken again names the body that has it now."""
    record["treeish"] = Body(
        id="treeish",
        kind=Kind.PMC,
        name="Treeish",
        pmc=[Membership(uid="old")],
        former=[Former(id="arbustum", name="Arbustum")],
    )

    await write.carry_out(change("arbustum", Kind.PMC, What.ESTABLISHED))

    assert fake_ldap.projects["cn=arbustum"].owners_set == ["bt"]


async def test_a_pmc_established_with_nobody_on_it_is_refused_not_written_empty(fake_ldap, record) -> None:
    """LDAP's schema refuses a group of names with no member, and a write it refused would read the same
    whatever the reason."""
    record["flume"] = Body(id="flume", kind=Kind.PMC, name="Flume")

    with pytest.raises(LookupError, match="nobody on the PMC"):
        await write.carry_out(change("flume", Kind.PMC, What.ESTABLISHED))

    assert fake_ldap.created == []


async def test_a_pmc_with_no_group_fails_rather_than_passing_quietly(fake_ldap, record) -> None:
    with pytest.raises(LookupError):
        await write.carry_out(change("nogroup", Kind.PMC, What.JOINED, "newbie"))


@pytest.mark.parametrize("what", [What.CHAIR, What.ENDED])
async def test_pmc_chairs_is_squared_with_the_records_chairs(fake_ldap, record, what: What) -> None:
    """Current PMCs' chairs only, and only one somebody holds: not an ended PMC's, not a committee's,
    not a vacant one."""
    await write.carry_out(change("arbustum", Kind.PMC, what, "bt"))

    assert sorted(fake_ldap.services["cn=pmc-chairs"].member_uids) == ["bt", "zulalila"]


async def test_a_director_seated_and_one_leaving_are_cn_board(fake_ldap, record) -> None:
    board = fake_ldap.services["cn=board"]

    await write.carry_out(change("board", Kind.BOARD, What.JOINED, "newdirector"))
    await write.carry_out(change("board", Kind.BOARD, What.LEFT, "gone"))

    assert sorted(board.member_uids) == ["newdirector", "sitting"]


async def test_the_directory_reads_a_group_it_writes_holding_the_audits_lock(fake_ldap, record, monkeypatch) -> None:
    """A change event read between the directory's reading of a group and its write is logged, and then
    the write's `before` undoes it in the log: a removal nobody made."""
    held = []

    async def find_service(filter: str, conn: Any) -> FakeGroup | None:
        held.append(audit.LOCK.locked())
        return fake_ldap.services.get(filter)

    monkeypatch.setattr(ldap.Service, "find_one", find_service)

    await write.carry_out(change("board", Kind.BOARD, What.JOINED, "newdirector"))

    assert held and all(held), held


async def test_a_change_made_between_the_directorys_reading_and_its_write_is_somebody_elses(fake_ldap, record) -> None:
    """Its change event, read after the write, names the directory as the last to modify the group."""
    board = fake_ldap.services["cn=board"]

    async def modify(conn: Any) -> None:
        # LDAP holds the directory's write and what somebody else added after the directory read it
        fake_ldap.services["cn=board"] = FakeGroup([*board.member_uids, "sneaky"])

    board.modify = modify  # type: ignore[method-assign]

    await write.carry_out(change("board", Kind.BOARD, What.JOINED, "newdirector"))

    assert [(r.value, r.by, r.unexpected) for r in fake_ldap.audit] == [
        ("newdirector", "directory", False),
        ("sneaky", None, True),
    ]


async def test_an_ldap_event_is_read_again_by_the_directory_and_nothing_more(app, monkeypatch) -> None:
    """The entry the event names, and not everything again."""
    calls: list[tuple[str, Any]] = []

    async def observe(dn: str | None) -> bool:
        calls.append(("observe", dn))
        return False

    async def reread() -> None:
        calls.append(("reread", None))

    monkeypatch.setattr(audit, "observe", observe)
    # without LDAP the real reread returns before it reads anything, so a needless one would leave no trace
    monkeypatch.setattr(directory, "reread", reread)

    await directory.on_ldap_event({"dn": "uid=bt,ou=people,dc=apache,dc=org"})

    assert calls == [("observe", "uid=bt,ou=people,dc=apache,dc=org")]


async def test_an_ldap_event_the_directory_cannot_read_again_reads_everything_again(app, monkeypatch) -> None:
    calls: list[str] = []

    async def observe(dn: str | None) -> bool:
        raise RuntimeError("LDAP went away")

    async def reread() -> None:
        calls.append("reread")

    monkeypatch.setattr(audit, "observe", observe)
    monkeypatch.setattr(directory, "reread", reread)

    await directory.on_ldap_event({"dn": "uid=bt,ou=people,dc=apache,dc=org"})

    assert calls == ["reread"], "the account the event named would wait for the daily reading"


@pytest.mark.parametrize(
    ("kind", "what"),
    [
        (Kind.PMC, What.RENAMED),
        (Kind.BOARD_COMMITTEE, What.JOINED),
        (Kind.EXECUTIVE_OFFICE, What.HOLDER),
        (Kind.PRESIDENTS_COMMITTEE, What.CHAIR),
    ],
)
async def test_what_has_nothing_in_ldap_touches_nothing(fake_ldap, record, kind: Kind, what: What) -> None:
    """A rename is the infrastructure rename's, by hand. Committees and offices have no group."""
    await write.carry_out(change("arbustum", kind, what, "someone"))

    groups = [*fake_ldap.services.values(), *fake_ldap.projects.values()]
    assert [group.modified for group in groups] == [0] * len(groups)
    assert fake_ldap.created == []


# --- catching up on the roster's changes --------------------------------------------------------


@pytest.fixture
async def with_a_directory(running_app, monkeypatch):
    """A directory configured, and every change it is asked to carry out recorded instead."""
    monkeypatch.setattr(
        config.get(), "ldap", config.LDAPConfig(uri="ldap://example.invalid", binddn="cn=test", bindpw="")
    )
    carried: list[roster_client.Change] = []

    async def record(roster_change: roster_client.Change) -> None:
        carried.append(roster_change)

    monkeypatch.setattr(write, "carry_out", record)
    async with running_app.app_context():
        yield carried


@pytest.fixture
def log(roster_fake: RosterFake) -> Callable[..., Awaitable[list[int]]]:
    """Log a committer joining Arbustum per uid in the roster's change log, as the roster would, and answer their
    ids."""

    async def logged(*uids: str) -> list[int]:
        return [
            roster_fake.change(
                body_id="arbustum", body_kind="pmc", body_name="Arbustum", change="committer-joined", uid=uid
            )["id"]
            for uid in uids
        ]

    return logged


async def test_the_changes_are_carried_out_once_and_in_order(with_a_directory, log) -> None:
    ids = await log("first", "second", "third")

    await directory.catch_up()
    await directory.catch_up()

    assert [c.uid for c in with_a_directory] == ["first", "second", "third"]
    assert (await directory_service.get_roster_cursor(directory.CONSUMER)).applied_through == ids[-1]


async def test_a_failed_change_holds_back_every_later_one_until_it_goes_through(
    with_a_directory, log, monkeypatch
) -> None:
    """A member added and then removed must reach LDAP in that order."""
    ids = await log("first", "refused", "after")

    async def refuse(roster_change: roster_client.Change) -> None:
        if roster_change.uid == "refused":
            raise ConnectionError("the directory hung up")
        with_a_directory.append(roster_change)

    monkeypatch.setattr(write, "carry_out", refuse)
    await directory.catch_up()

    cursor = await directory_service.get_roster_cursor(directory.CONSUMER)
    assert [c.uid for c in with_a_directory] == ["first"]
    assert (cursor.applied_through, cursor.stopped_at, cursor.detail) == (
        ids[0],
        ids[1],
        "ConnectionError: the directory hung up",
    )

    async def accept(roster_change: roster_client.Change) -> None:
        with_a_directory.append(roster_change)

    monkeypatch.setattr(write, "carry_out", accept)
    await directory.catch_up()

    cursor = await directory_service.get_roster_cursor(directory.CONSUMER)
    assert [c.uid for c in with_a_directory] == ["first", "refused", "after"]
    assert (cursor.applied_through, cursor.stopped_at, cursor.detail) == (ids[-1], None, None)


async def test_an_instance_in_dev_mode_writes_no_directory(with_a_directory, log, monkeypatch) -> None:
    monkeypatch.setattr(config.get().base, "dev_mode", True)
    ids = await log("first")

    await directory.catch_up()

    assert with_a_directory == []
    assert (await directory_service.get_roster_cursor(directory.CONSUMER)).applied_through == ids[-1], "and passes it"


async def test_with_no_directory_configured_nothing_is_carried_out_or_passed(running_app, log) -> None:
    """Nothing was tried, so the place stays: the log keeps the change for the day there is a directory."""
    async with running_app.app_context():
        assert config.get().is_ldap_configured() is False, "this suite runs without a directory"
        await log("first")

        await directory.catch_up()

        assert (await directory_service.get_roster_cursor(directory.CONSUMER)).applied_through == 0


async def test_each_change_carried_out_is_logged_with_its_number_body_and_uid(with_a_directory, log, caplog) -> None:
    """For a reader of the log who wants to know what an announcement led to: each change, then the range."""
    caplog.set_level(logging.INFO, logger="app.directory")
    ids = await log("first", "second")

    await directory.catch_up()
    await directory.catch_up()

    lines = [record.getMessage() for record in caplog.records if record.name == "app.directory"]
    assert lines == [
        f"directory: roster change #{ids[0]}: committer-joined pmc Arbustum (first)",
        f"directory: roster change #{ids[1]}: committer-joined pmc Arbustum (second)",
        lines[2],
        f"directory: no roster change after #{ids[1]}",
    ]
    assert re.fullmatch(rf"directory: carried out roster changes #{ids[0]} to #{ids[1]} in \d+\.\d\d s", lines[2])


async def test_in_dev_mode_the_log_says_a_change_was_not_written(with_a_directory, log, monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.directory")
    monkeypatch.setattr(config.get().base, "dev_mode", True)
    ids = await log("first")

    await directory.catch_up()

    assert (
        f"directory: roster change #{ids[0]}: committer-joined pmc Arbustum (first), not written to LDAP in dev mode"
        in caplog.messages
    )


async def test_a_catch_up_that_stopped_says_so_to_the_listener(with_a_directory, log, monkeypatch) -> None:
    ids = await log("refused")

    async def refuse(roster_change: roster_client.Change) -> None:
        raise ConnectionError("the directory hung up")

    monkeypatch.setattr(write, "carry_out", refuse)

    assert await directory.catch_up() == f"it stopped at roster change #{ids[0]}; the log says why"


async def test_a_catch_up_with_no_directory_says_it_applies_nothing(running_app, log) -> None:
    async with running_app.app_context():
        await log("first")

        assert await directory.catch_up() == "it applies none of the roster's changes: no LDAP configured"


async def test_a_catch_up_that_carried_everything_out_says_nothing(with_a_directory, log) -> None:
    await log("first")

    assert await directory.catch_up() is None


async def test_an_ldap_event_is_logged_with_the_entry_it_reads_again(with_a_directory, monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.directory")
    read: list[str] = []

    async def observe(dn: str) -> None:
        read.append(dn)

    monkeypatch.setattr(audit, "observe", observe)
    await directory.on_ldap_event({"dn": "uid=zed,ou=people,dc=apache,dc=org"})

    assert read == ["uid=zed,ou=people,dc=apache,dc=org"]
    assert "directory: LDAP changed uid=zed,ou=people,dc=apache,dc=org, reading it again" in caplog.messages


# --- a reading on demand, which BAT core asks for before its reporting digest ----------------------


async def test_a_reading_on_demand_answers_once_it_is_over(running_app, bat, monkeypatch) -> None:
    """`POST /api/directory/refresh`, as BAT core asks it: the reading runs through `to_the_end`, in the request's app
    context, and the answer is `null` once it is over."""
    read: list[bool] = []

    async def reread() -> None:
        read.append(True)

    monkeypatch.setattr(directory, "reread", reread)
    response = await running_app.test_client().post("/api/directory/refresh", headers={"Authorization": bat.bearer()})

    assert (response.status_code, await response.get_data(as_text=True)) == (200, "null")
    assert read == [True]


# --- what the directory says of itself to BAT core's server status page -------------------------


async def _status(running_app, bat) -> dict[str, Any]:
    """`GET /api/directory/status`, asked as BAT core asks it for its server status page."""
    response = await running_app.test_client().get("/api/directory/status", headers={"Authorization": bat.bearer()})
    answer = await response.get_json()
    assert response.status_code == 200, answer
    return answer


async def test_the_status_answers_the_directorys_place_in_the_roster_s_changes(
    with_a_directory, running_app, bat, log
) -> None:
    ids = await log("first", "refused")
    await directory_service.save_roster_cursor(
        RosterCursor(consumer=directory.CONSUMER, applied_through=ids[0], stopped_at=ids[1], detail="boom")
    )

    answer = await _status(running_app, bat)

    assert answer["cursor"] == {"applied_through": ids[0], "stopped_at": ids[1], "detail": "boom"}
    assert answer["idle"] is None


async def test_the_status_says_why_the_directory_carries_nothing_out(running_app, bat) -> None:
    assert (await _status(running_app, bat))["idle"] == "no LDAP configured"


async def test_the_status_answers_the_newest_unsettled_changes_made_round_the_directory(
    with_a_directory, running_app, bat
) -> None:
    board = audit.dn_of_service("board")
    made_round = [
        DirectoryAudit(entry=board, attribute="member", change="added", value=f"u{n}", by="someone", unexpected=True)
        for n in range(30)
    ]
    await directory_service.save_directory_audit(
        [
            *made_round,
            DirectoryAudit(
                entry=board, attribute="member", change="added", value="kept", unexpected=True, settled_how="kept"
            ),
            DirectoryAudit(entry=board, attribute="member", change="added", value="seated", by="directory"),
        ]
    )

    unexpected = (await _status(running_app, bat))["unexpected"]

    assert [row["value"] for row in unexpected] == [f"u{n}" for n in range(29, 5, -1)], "the newest 24, newest first"
    assert (unexpected[0]["entry"], unexpected[0]["attribute"], unexpected[0]["change"], unexpected[0]["by"]) == (
        board,
        "member",
        "added",
        "someone",
    )


async def test_the_status_answers_the_last_comparison_with_the_roster(
    with_a_directory, running_app, bat, monkeypatch
) -> None:
    import datetime

    from app.directory import drift

    monkeypatch.setattr(drift._STATUS, "last", None)
    assert (await _status(running_app, bat))["drift"] is None

    checked = datetime.datetime(2025, 4, 1, 2, 0, tzinfo=datetime.UTC)
    monkeypatch.setattr(drift._STATUS, "last", drift.Drift(checked, ["cn=board: missing jorn"]))
    answer = (await _status(running_app, bat))["drift"]
    assert (datetime.datetime.fromisoformat(answer["checked_at"]), answer["differences"]) == (
        checked,
        ["cn=board: missing jorn"],
    )


async def test_a_write_ldap_refuses_is_not_logged_as_made(fake_ldap, record) -> None:
    group = fake_ldap.projects["cn=arbustum"]

    async def refuse(conn: Any) -> None:
        raise RuntimeError("insufficient access")

    group.modify = refuse  # type: ignore[method-assign]

    with pytest.raises(RuntimeError):
        await write.carry_out(change("arbustum", Kind.PMC, What.COMMITTER_JOINED, "coder"))

    assert fake_ldap.audit == []
