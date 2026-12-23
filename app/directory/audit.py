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

"""The directory's audit log: every change to LDAP it made, and every one it saw somebody else make.

Its own writes are logged as `write` makes them (`wrote`), with the roster change each carries out.
Anybody else's - Whimsy, a person with the rights, Infra's scripts - is seen on LDAP's change event,
which names the entry that changed: the directory reads that entry again and logs what is different
from the last time it read it (`observe`), with whoever LDAP names as the last to modify it. A change
by somebody else to a group the directory writes is `unexpected`, and the server status page lists it:
LDAP is the records' projection, and a change made round them is one the records do not know. Until
the roster is of record, a PMC's roster is committee-info.txt's and Whimsy writes its group as a matter
of course, so only cn=pmc-chairs and cn=board are watched that closely.

What a group was is kept in memory, and every reading compared with it - and every write of the
directory's own - holds `LOCK`, so that neither lands between the other's read and compare. The last
reading of each group and each account is saved with the rows it found (`SeenGroup`, `SeenPerson`), and
read back at startup (`load`): the first reading after a restart compares with it, and logs what changed
while the directory was stopped, with whoever LDAP names as the last to modify a group. Only the first
reading ever is where the log starts, and logs nothing; the daily comparison with the roster (`drift`)
is what finds a change nobody saw.
"""

from __future__ import annotations

import dataclasses
import logging
import re
from typing import Any, Final

from app import config, read_only
from app.directory import ldap, people, service
from app.directory.dns import PROJECTS, project_dns
from app.directory.tables import DirectoryAudit, SeenGroup, SeenPerson
from app.loop_lock import LoopLock
from app.roster import client as roster_client

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

BY_DIRECTORY: Final[str] = "directory"

SERVICES: Final[str] = "ou=groups,ou=services,dc=apache,dc=org"
PEOPLE: Final[str] = "ou=people,dc=apache,dc=org"

_RDN: Final[re.Pattern[str]] = re.compile(r"^(?P<attr>uid|cn)=(?P<value>[^,]+),(?P<parent>.+)$", re.IGNORECASE)

LOCK: Final = LoopLock()
"""Held from a group's reading to its comparison with the last, and from the directory's own reading of
a group, through its write, to its logging."""


@dataclasses.dataclass(frozen=True)
class Group:
    """A group's people as LDAP had them when it was read."""

    members: frozenset[str] = frozenset()
    owners: frozenset[str] = frozenset()

    @classmethod
    def of(cls, group: ldap.PeopleGroup) -> Group:
        """A group as an entry about to be written, or just written, holds it. A service group has no
        owners, and a project group may have none: bonsai raises `KeyError` for an attribute absent."""
        try:
            owners = frozenset(getattr(group, "owner_uids", []))
        except KeyError:
            owners = frozenset()
        return cls(members=frozenset(group.member_uids), owners=owners)


@dataclasses.dataclass
class _Seen:
    groups: dict[str, Group] = dataclasses.field(default_factory=dict)
    """Each group by dn, as last read or written."""
    saved_groups: dict[str, Group] = dataclasses.field(default_factory=dict)
    """Each group by dn as the database has it: what `_save` compares `groups` with, to write what differs."""
    saved_people: dict[str, people.Person] = dataclasses.field(default_factory=dict)
    """Each account by uid as the database has it, compared with the people cache in the same way."""


_SEEN: Final = _Seen()


def dn_of_service(cn: str) -> str:
    return f"cn={cn},{SERVICES}"


def _differences(dn: str, before: Group, after: Group) -> list[DirectoryAudit]:
    rows = []
    for attribute, was, now in (("member", before.members, after.members), ("owner", before.owners, after.owners)):
        rows += [DirectoryAudit(entry=dn, attribute=attribute, change="added", value=uid) for uid in sorted(now - was)]
        rows += [
            DirectoryAudit(entry=dn, attribute=attribute, change="removed", value=uid) for uid in sorted(was - now)
        ]
    return rows


def _watched(dn: str) -> bool:
    """Whether a change somebody else makes to this group, of those the directory writes, is unexpected."""
    return dn.endswith(f",{SERVICES}") or config.get().roster.of_record


async def wrote(
    dn: str, before: Group, after: Group, roster_change: int | None, read_back: Group | None = None
) -> None:
    """Log the directory's own write to a group, and remember what the group is now. Call it holding
    `LOCK`, from the directory's reading of the group to here. What the group held before the write and
    the directory had not seen is somebody else's change, which the write would otherwise absorb: it is
    logged first, with nobody named, since the reading that carried it was not the directory's. What
    the group `read_back` after the write holds beyond what was written is somebody else's too, made
    between the reading and the write; its change event, read later, names the directory as the last
    to modify the group, so it is logged here, after the write."""
    seen = _SEEN.groups.get(dn)
    _SEEN.groups[dn] = read_back if read_back is not None else after
    unseen = _differences(dn, seen, before) if seen is not None else []
    meanwhile = _differences(dn, after, read_back) if read_back is not None else []
    for row in unseen + meanwhile:
        row.unexpected = _watched(dn)
    written = _differences(dn, before, after)
    for row in written:
        row.by, row.roster_change = BY_DIRECTORY, roster_change
    try:
        await _save(unseen + written + meanwhile)
    except Exception:
        # the audit is a record of LDAP, not a condition of writing it: the write has happened
        _LOGGER.exception("directory: could not log the write to %s", dn)


async def owned_groups() -> set[str]:
    """The dns of the groups the directory writes: each current PMC's project group, under every name
    it may still have, and cn=pmc-chairs and cn=board."""
    bodies = await roster_client.record()
    projects = {
        dn for body in bodies if body.kind == roster_client.Kind.PMC and body.current for dn in project_dns(body)
    }
    return projects | {dn_of_service("pmc-chairs"), dn_of_service("board")}


def _who(dn: str) -> str:
    """A person's uid for a person's dn, and the dn of anything else - a service's account - each
    spelled one way, so that two spellings of one account compare equal."""
    dn = dn.replace(" ", "").lower()
    match = _RDN.match(dn)
    if match is not None and match["attr"] == "uid" and match["parent"] == PEOPLE:
        return match["value"]
    return dn


def _modifier(entry: Any) -> str | None:
    """Who LDAP names as the last to modify the entry."""
    values = entry.get("modifiersName") if entry is not None else None
    return _who(str(values[0])) if values else None


async def _search(parent: str, filter_exp: str) -> dict[str, tuple[Group, str | None]]:
    """The groups under `parent` the filter matches, by dn, each with who last modified it."""
    attributes = ["cn", "member", "modifiersName"] + (["owner"] if parent == PROJECTS else [])
    async with ldap.connect() as conn:
        found = await conn.search(parent, filter_exp, attributes)
    groups = {}
    for entry in found:
        cn = entry.get("cn")
        if not cn:
            continue
        members = frozenset(ldap.uid_of(str(dn)) for dn in entry.get("member", []))
        owners = frozenset(ldap.uid_of(str(dn)) for dn in entry.get("owner", []))
        groups[f"cn={str(cn[0]).lower()},{parent}"] = Group(members=members, owners=owners), _modifier(entry)
    return groups


async def _search_owned() -> dict[str, tuple[Group, str | None]]:
    owned = await owned_groups()
    found = await _search(PROJECTS, "cn=*") | await _search(SERVICES, "(|(cn=pmc-chairs)(cn=board))")
    return {dn: read for dn, read in found.items() if dn in owned}


async def read_owned() -> dict[str, Group]:
    """Every group the directory writes, as LDAP has it now - two searches, not one per group. A group
    the directory should write and LDAP does not have is absent."""
    return {dn: group for dn, (group, _by) in (await _search_owned()).items()}


def _bound_as() -> str | None:
    """Who the directory writes LDAP as, the way `_modifier` names it."""
    ldap_config = config.get().ldap
    return _who(ldap_config.binddn) if ldap_config is not None else None


def _noted(dn: str, after: Group, by: str | None, owned: bool) -> list[DirectoryAudit]:
    """How the group changed since it was last read or written, and remember it as it is now. The first
    reading of a group is where it starts, and is no change."""
    before = _SEEN.groups.get(dn)
    _SEEN.groups[dn] = after
    if before is None:
        return []
    rows = _differences(dn, before, after)
    for row in rows:
        row.by, row.unexpected = by, owned and _watched(dn) and by != _bound_as()
    return rows


async def _observe_group(dn: str, cn: str, parent: str) -> list[DirectoryAudit]:
    owned = dn in await owned_groups()
    async with LOCK:
        read = (await _search(parent, f"cn={ldap.escaped(cn)}")).get(dn)
        if read is None:
            _LOGGER.info("directory: %s is not in LDAP", dn)
            return []
        after, by = read
        return _noted(dn, after, by, owned)


def _person_rows(changed: people.Changed, dn: str) -> list[DirectoryAudit]:
    before, after = changed.before, changed.after
    if before is None or after is None:
        change = "added" if before is None else "removed"
        return [DirectoryAudit(entry=dn, attribute="account", change=change, value=changed.uid)]
    rows = []
    if before.name != after.name:
        rows.append(DirectoryAudit(entry=dn, attribute="name", change="changed", value=after.name, before=before.name))
    if before.mail != after.mail:
        rows.append(
            DirectoryAudit(
                entry=dn, attribute="mail", change="changed", value=" ".join(after.mail), before=" ".join(before.mail)
            )
        )
    return rows


_HELD: list[DirectoryAudit] = []
"""What a reading found and could not write yet - while the directory was read-only, or when the save failed - written
with the next: the last reading of each group moves on with each reading, so a change not written then would be logged
by none."""


_SAVING: Final = LoopLock()
"""One save at a time: what is held stays held until it is saved, and two saves at once would both write it."""


async def _save(rows: list[DirectoryAudit]) -> None:
    """Write `rows`, with what was held and the readings they were found against. While read-only the readings wait
    too: a restart then loses what was held, and the saved reading, older, finds it again."""
    _HELD.extend(rows)
    async with _SAVING:
        # under the lock: a save that waited for another may find the directory made read-only meanwhile
        if await read_only.refusal() is not None:
            if rows:
                _LOGGER.info("read-only: %d changes in LDAP held until the directory is writable again", len(rows))
            return
        saved = list(_HELD)
        groups, accounts = _unsaved()
        await service.save_directory_audit(
            saved,
            groups={
                dn: SeenGroup(dn=dn, members=sorted(g.members), owners=sorted(g.owners)) for dn, g in groups.items()
            },
            people={
                uid: SeenPerson(uid=uid, name=p.name, mail=list(p.mail)) if p is not None else None
                for uid, p in accounts.items()
            },
        )
        # only once they are saved: a save that fails keeps them for the next reading
        del _HELD[: len(saved)]
        _SEEN.saved_groups |= groups
        _SEEN.saved_people = {uid: p for uid, p in (_SEEN.saved_people | accounts).items() if p is not None}
    for row in saved:
        if row.unexpected:
            _LOGGER.warning("directory: %s %s %s %s by %s", row.entry, row.attribute, row.change, row.value, row.by)


def _unsaved() -> tuple[dict[str, Group], dict[str, people.Person | None]]:
    """Each group and each account whose reading differs from the one saved; None for an account that is gone. No
    account before the first reading of them all."""
    groups = {dn: group for dn, group in _SEEN.groups.items() if _SEEN.saved_groups.get(dn) != group}
    read = people.as_read()
    if read is None:
        return groups, {}
    accounts: dict[str, people.Person | None] = {
        uid: person for uid, person in read.items() if _SEEN.saved_people.get(uid) != person
    }
    return groups, accounts | dict.fromkeys(_SEEN.saved_people.keys() - read.keys())


async def load() -> None:
    """At startup, before the first reading: the last reading of each group and each account, saved by the last run, for
    the first reading to compare with. Nothing to compare without LDAP."""
    if not config.get().is_ldap_configured():
        return
    groups = await service.get_seen_groups()
    _SEEN.saved_groups = {
        dn: Group(members=frozenset(g.members), owners=frozenset(g.owners)) for dn, g in groups.items()
    }
    _SEEN.groups.update(_SEEN.saved_groups)
    accounts = await service.get_seen_people()
    _SEEN.saved_people = {uid: people.Person(uid, p.name, tuple(p.mail)) for uid, p in accounts.items()}
    people.restore(_SEEN.saved_people)


async def flush() -> None:
    """Write what was held while the directory was read-only, now rather than at the next reading."""
    await _save([])


async def observe(dn: str | None) -> bool:
    """Read the entry LDAP's change event names again, log how it changed, and answer whether anything
    did. An event that names no entry this reads - another kind of group, or none at all - changes
    nothing here."""
    if not config.get().is_ldap_configured():
        return False
    match = _RDN.match((dn or "").replace(" ", "").lower())
    if match is None:
        return False
    attr, value, parent = match["attr"], match["value"], match["parent"]
    entry = f"{attr}={value},{parent}"
    if attr == "uid" and parent == PEOPLE:
        changed = await people.refresh_person(value)
        rows = _person_rows(changed, entry) if changed is not None else []
    elif attr == "cn" and parent in (SERVICES, PROJECTS):
        rows = await _observe_group(entry, value, parent)
    else:
        return False
    await _save(rows)
    return bool(rows)


async def reread() -> int:
    """Read every account and every group the directory writes again, and log what changed since the
    last reading: at startup, against the last run's (`load`); after a gap in LDAP's events; and once a
    day. Answers how many changes it logged."""
    accounts = [
        row for changed in await people.refresh() for row in _person_rows(changed, f"uid={changed.uid},{PEOPLE}")
    ]
    # saved before the roster is asked for the groups: the accounts are compared with this reading from now on, so
    # what changed in them is logged now or never
    await _save(accounts)
    async with LOCK:
        owned = await _search_owned()
    groups = [row for dn, (group, by) in owned.items() for row in _noted(dn, group, by, owned=True)]
    await _save(groups)
    return len(accounts) + len(groups)


def forget() -> None:
    """Drop every group's last reading from memory, as a restart would; what was saved stays (`load`). For tests."""
    _SEEN.groups.clear()
    _SEEN.saved_groups.clear()
    _SEEN.saved_people.clear()
