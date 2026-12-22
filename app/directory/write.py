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

"""Carrying one of the roster's changes out against LDAP.

A PMC is a project group, `cn=` the slug of its name as the feed names a project: its PMC are the
group's owners and members both, its committers members. A director is a member of cn=board, and
cn=pmc-chairs is squared with the chairs the roster's record has. Nothing else the roster holds has
anything in LDAP. Every write is idempotent - a member added only where missing, one removed only
where present - so a change carried out again, after a failure part way, does no harm.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

from app import read_only
from app.directory import audit, dns, ldap
from app.roster import client as roster_client
from app.roster.client import VACANT, Kind, What
from app.slugs import slugify_committee

if TYPE_CHECKING:
    from app.directory.ldap import Connection
    from app.roster.client import Body

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


async def _body(change: roster_client.Change) -> Body | None:
    """The body the change was made to, as the record has it now - under a later id, where it has been
    renamed since."""
    bodies = await roster_client.record()
    return next((body for body in bodies if body.id == change.body_id), None) or next(
        (body for body in bodies if any(f.id == change.body_id for f in body.former)), None
    )


def _cns(change: roster_client.Change, body: Body | None) -> list[str]:
    """Where the PMC's group may be: where the daily comparison looks first (`dns.project_cns`) - so that
    where Infra copied the group rather than renaming it, the write goes to the one the comparison reads -
    and then under the name and id the change was logged with. A change logged before a rename and carried
    out after Infra renamed the group finds it only under the name the record has now."""
    known = dns.project_cns(body) if body is not None else []
    return list(dict.fromkeys([*known, *dns.name_cns(change.body_name), change.body_id]))


async def _found(change: roster_client.Change, body: Body | None, conn: Connection) -> tuple[str, ldap.Project] | None:
    for cn in _cns(change, body):
        project = await ldap.Project.find_one(f"cn={cn}", conn)
        if project is not None:
            return cn, project
    return None


async def _project(change: roster_client.Change, conn: Connection) -> tuple[str, ldap.Project]:
    body = await _body(change)
    found = await _found(change, body, conn)
    if found is None:
        raise LookupError(f"no project group, under any of {', '.join(_cns(change, body))}")
    return found


async def _establish(change: roster_client.Change, conn: Connection) -> None:
    """The group, with the PMC the record has now as its owners - or, where it exists under any name the
    PMC has had, squared with them. A new one is named for the PMC's name now."""
    body = await _body(change)
    owners = body.members() if body is not None else []
    found = await _found(change, body, conn)
    cn, project = found if found is not None else (slugify_committee(body.name if body else change.body_name), None)
    if project is None and not owners:
        # a group of names with nobody in it is refused by LDAP's schema
        raise LookupError(f"nobody on the PMC to create project group {cn} with")
    if project is None:
        _LOGGER.info("[LDAP] creating project %s", cn)
        created = audit.Group(members=frozenset(owners), owners=frozenset(owners))
        await ldap.Project.add(cn, owners, conn)
        await audit.wrote(dns.dn_of_project(cn), audit.Group(), created, change.id)
        return
    _LOGGER.info("[LDAP] set owners for project %s", cn)
    before = audit.Group.of(project)
    project.set_owners(owners)
    for uid in owners:
        if uid not in project.member_uids:
            project.add_member(uid)
    await _modify(project, dns.dn_of_project(cn), before, change, conn)


def _stays_a_member(what: What, body: Body | None, uid: str) -> bool:
    """Whether somebody leaving the PMC or the committers keeps the group's membership - the project's
    access: while the record has them on either still. Where it tracks no committers, one leaving the
    PMC may be a committer all the same, and keeps it."""
    if body is not None and uid in body.members():
        return True
    if body is None or body.committers is None:
        return what == What.LEFT
    return any(m.uid == uid and m.current for m in body.committers)


async def _membership(change: roster_client.Change, conn: Connection) -> None:
    """A PMC member is an owner and a member of the group, and a committer a member. Leaving either list
    takes the membership only from somebody on neither: a PMC member who leaves the committers keeps it,
    as one leaving the PMC does as a committer. Each reads the record as it is now, so the two halves of
    a leave of both end it in either order."""
    cn, project = await _project(change, conn)
    before = audit.Group.of(project)
    uid = change.uid or ""
    what = What(change.change)
    if what == What.JOINED and uid not in project.owner_uids:
        project.add_owner(uid)
    if what in (What.JOINED, What.COMMITTER_JOINED) and uid not in project.member_uids:
        project.add_member(uid)
    if what == What.LEFT and uid in project.owner_uids:
        project.remove_owner(uid)
    if (
        what in (What.LEFT, What.COMMITTER_LEFT)
        and uid in project.member_uids
        and not _stays_a_member(what, await _body(change), uid)
    ):
        project.remove_member(uid)
    _LOGGER.info("[LDAP] project %s: %s %s", cn, uid, what)
    await _modify(project, dns.dn_of_project(cn), before, change, conn)


async def roster_chairs() -> dict[str, str | None]:
    """Every current PMC's chair by the slug of its name, None where nobody chairs it: what cn=pmc-chairs
    is squared with. A vacant chair is `notinavail`, which the record carries as read."""
    return {
        slugify_committee(body.name): None if body.chair in (None, VACANT) else body.chair
        for body in await roster_client.record()
        if body.kind == Kind.PMC and body.current
    }


async def _sync_pmc_chairs(change: roster_client.Change, conn: Connection) -> None:
    chair_uids = {chair for chair in (await roster_chairs()).values() if chair is not None}
    pmc_chairs = await ldap.Service.find_one("cn=pmc-chairs", conn)
    if pmc_chairs is None:
        raise LookupError("no cn=pmc-chairs group")
    before = audit.Group.of(pmc_chairs)

    existing = set(pmc_chairs.member_uids)
    for uid in existing - chair_uids:
        _LOGGER.info("[LDAP] removing user %s from pmc-chairs", uid)
        pmc_chairs.remove_member(uid)
    for uid in chair_uids - existing:
        _LOGGER.info("[LDAP] adding user %s to pmc-chairs", uid)
        pmc_chairs.add_member(uid)

    await _modify(pmc_chairs, audit.dn_of_service("pmc-chairs"), before, change, conn)


async def _seat(change: roster_client.Change, conn: Connection) -> None:
    board = await ldap.Service.find_one("cn=board", conn)
    if board is None:
        raise LookupError("no cn=board group")
    before = audit.Group.of(board)
    uid = change.uid or ""
    if change.change == What.JOINED and uid not in board.member_uids:
        _LOGGER.info("[LDAP] adding %s to cn=board", uid)
        board.add_member(uid)
    elif change.change == What.LEFT and uid in board.member_uids:
        _LOGGER.info("[LDAP] removing %s from cn=board", uid)
        board.remove_member(uid)
    await _modify(board, audit.dn_of_service("board"), before, change, conn)


async def _modify(
    group: ldap.PeopleGroup, dn: str, before: audit.Group, change: roster_client.Change, conn: Connection
) -> None:
    """Write the group, read it back, and log what the write changed in it. What else the reading back
    holds was written by somebody else between the directory's reading and its write, and is theirs."""
    await group.modify(conn)
    kind = ldap.Project if dn.endswith(f",{dns.PROJECTS}") else ldap.Service
    try:
        found = await kind.find_one(dn.split(",", 1)[0], conn)
    except Exception:
        _LOGGER.exception("directory: could not read %s back after writing it", dn)
        found = None
    await audit.wrote(dn, before, audit.Group.of(group), change.id, audit.Group.of(found) if found else None)


_PMC: Final = {
    What.ESTABLISHED: _establish,
    What.JOINED: _membership,
    What.LEFT: _membership,
    What.COMMITTER_JOINED: _membership,
    What.COMMITTER_LEFT: _membership,
}


async def carry_out(change: roster_client.Change) -> None:
    """Make the directory say what this change says. Raises on anything it could not write.

    A rename is the infrastructure rename's, done by hand with the rest of it."""
    # the backstop under every write to LDAP, past the gates in front of it: a catch-up the switch caught half way
    await read_only.refuse_to_write()
    kind, what = Kind(change.body_kind), What(change.change)
    # held from each group's reading to its logging: a change event read in between would be logged,
    # and then undone in the log by the write's `before` - a removal nobody made
    async with ldap.connect() as conn, audit.LOCK:
        if kind == Kind.PMC and what in _PMC:
            await _PMC[what](change, conn)
        if kind == Kind.PMC and what in (What.ESTABLISHED, What.ENDED, What.CHAIR):
            await _sync_pmc_chairs(change, conn)
        if kind == Kind.BOARD and what in (What.JOINED, What.LEFT):
            await _seat(change, conn)
