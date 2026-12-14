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

"""The five public files Whimsy publishes of LDAP, `public_ldap_*.json`, in the shapes Whimsy writes them
(apache/tooling-migration, phase 3): every account, and the groups under `ou=groups`, `ou=project`, `ou=services` and
`ou=auth`. Whimsy's generators are `www/roster/public_ldap_*.rb`; the comment at each builder below names what it
follows. people.apache.org, home.apache.org and others read the files, and httpd on whimsy.apache.org sends each
URL here once the comparison with Whimsy's file holds.

The files are built from one reading of LDAP every quarter of an hour (`build`), with the public names Secretary records
gives (`app.secretary_records.client.public_names`), the corrected creation dates (`people.stamp_of`) and the roster's
bodies and podlings. A source that cannot be read, or a reading that finds nothing, leaves the files it feeds as the
last build made them. Each file built is kept in the state directory too, and read back as the app starts (`load`), so
that a restart serves the last file rather than none. Nothing here is personal data: Whimsy publishes all of it.
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import json
import logging
import os
import re
from typing import TYPE_CHECKING, Any, Final

import bonsai
from asfauthz.quart.service_http import RefusedError, UnavailableError

from app import config
from app.directory import ldap, people
from app.loop_lock import LoopLock
from app.roster import client as roster
from app.roster.record import Kind
from app.secretary_records import client as secretary_records

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Iterable, Mapping, Sequence

    from bonsai import LDAPEntry

_LOGGER: Final = logging.getLogger(__name__)

PEOPLE: Final = "public_ldap_people.json"
GROUPS: Final = "public_ldap_groups.json"
PROJECTS: Final = "public_ldap_projects.json"
SERVICES: Final = "public_ldap_services.json"
AUTH: Final = "public_ldap_authgroups.json"
FILES: Final = (PEOPLE, GROUPS, PROJECTS, SERVICES, AUTH)

NO_PERSON: Final = "apldaptest"
"""An account Whimsy leaves out of the people file: it is no person."""

NOT_PUBLICISED: Final = "apldap"
"""A group Infra prefers not publicised, which Whimsy leaves out of the projects and services files, and not of the
groups and auth files."""

_NO_LOGIN: Final = ("/bin/false", "bin/nologin", "bin/no-cla")
"""What a `loginShell` holds for an account that may not log in (Whimsy's `Person#banned?`)."""

_UID_IN_DN: Final = re.compile(r"uid=(.*?),")

_GROUP_ATTRIBUTES: Final = ["cn", "member", "memberUid", "owner", "createTimestamp", "modifyTimestamp", "modifiersName"]
_PEOPLE_ATTRIBUTES: Final = ["uid", "cn", "loginShell", "asf-personalURL", "asf-pgpKeyFingerprint", "createTimestamp"]


@dataclasses.dataclass(frozen=True)
class Group:
    """One group entry, as the files publish it: its name - the cn its dn names - when LDAP made it and last changed
    it, who changed it, and the uids it holds."""

    name: str
    created: str | None
    modified: str
    modified_by: str
    members: tuple[str, ...]
    owners: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class Account:
    """One account, as `public_ldap_people.json` reads it from LDAP."""

    uid: str
    cn: str | None
    login_shell: str | None
    urls: tuple[str, ...]
    fingerprints: tuple[str, ...]
    created: str | None

    @property
    def no_login(self) -> bool:
        return self.login_shell is None or any(shell in self.login_shell for shell in _NO_LOGIN)


def _values(entry: LDAPEntry, name: str) -> list[str]:
    return [str(value) for value in entry.get(name) or ()]


def _value(entry: LDAPEntry, name: str) -> str | None:
    found = _values(entry, name)
    return found[0] if found else None


def _uids(dns: Iterable[str]) -> tuple[str, ...]:
    """The uids a group's `member` or `owner` names, by `uid=` in each dn, as Whimsy reads them."""
    return tuple(found[1] for dn in dns if (found := _UID_IN_DN.search(dn)) is not None)


def _group(entry: LDAPEntry, members: str) -> Group:
    """`entry` as a group whose people are under `members`: `memberUid` for the uids themselves, as Whimsy reads a
    unix group; `member` for dns, as it reads a project group; `member or memberUid` for dns, and the uids themselves
    where a group has no `member`, as it reads a service or an auth group."""
    dn = str(entry.dn)
    held: Sequence[str] = _values(entry, "memberUid") if members == "memberUid" else _uids(_values(entry, "member"))
    if members == "member or memberUid" and not held:
        held = _values(entry, "memberUid")
    return Group(
        name=dn.split(",", 1)[0].split("=", 1)[1],
        created=_value(entry, "createTimestamp"),
        modified=_value(entry, "modifyTimestamp") or "",
        modified_by=_value(entry, "modifiersName") or "",
        members=tuple(held),
        owners=_uids(_values(entry, "owner")),
    )


def _account(entry: LDAPEntry) -> Account | None:
    uid = _value(entry, "uid")
    if uid is None:
        return None
    return Account(
        uid=uid,
        cn=_value(entry, "cn"),
        login_shell=_value(entry, "loginShell"),
        urls=tuple(_values(entry, "asf-personalURL")),
        fingerprints=tuple(_values(entry, "asf-pgpKeyFingerprint")),
        created=_value(entry, "createTimestamp"),
    )


@dataclasses.dataclass(frozen=True)
class Reading:
    """What one reading of LDAP found for the files."""

    accounts: Sequence[Account]
    groups: Sequence[Group]
    projects: Sequence[Group]
    services: Sequence[Group]
    auth: Sequence[Group]


async def read() -> Reading:
    """Every account and every group the files publish, each base read one level deep, as Whimsy reads it."""
    async with ldap.connect() as conn:

        async def under(base: str, filter_exp: str, attributes: list[str]) -> list[LDAPEntry]:
            return await conn.search(base, filter_exp, attributes, one_level=True)

        accounts = await under("ou=people,dc=apache,dc=org", "(uid=*)", _PEOPLE_ATTRIBUTES)
        groups = await under("ou=groups,dc=apache,dc=org", "(cn=*)", _GROUP_ATTRIBUTES)
        projects = await under(ldap.Project.base(), "(cn=*)", _GROUP_ATTRIBUTES)
        services = await under(ldap.Service.base(), "(cn=*)", _GROUP_ATTRIBUTES)
        auth = await under("ou=auth,ou=groups,dc=apache,dc=org", "(cn=*)", _GROUP_ATTRIBUTES)
    return Reading(
        accounts=[found for entry in accounts if (found := _account(entry)) is not None],
        groups=[_group(entry, "memberUid") for entry in groups],
        projects=[_group(entry, "member") for entry in projects],
        services=[_group(entry, "member or memberUid") for entry in services],
        auth=[_group(entry, "member or memberUid") for entry in auth],
    )


def people_file(accounts: Iterable[Account], names: Mapping[str, str]) -> dict[str, Any]:
    """`public_ldap_people.json` (`public_ldap_people.rb`): each account by uid, in uid order, with its public name -
    iclas.txt's (`names`, from Secretary records), else LDAP's `cn` - and when it was made; `noLogin` for one that may
    not log in, and otherwise its personal urls and key fingerprints, sorted, where it has any."""
    published: dict[str, Any] = {}
    last_created = ""
    for account in sorted(accounts, key=lambda account: account.uid):
        if account.uid == NO_PERSON:
            continue
        created = people.stamp_of(account.uid, account.created)
        entry: dict[str, Any] = {"name": names.get(account.uid, account.cn), "createTimestamp": created}
        if account.no_login:
            entry["noLogin"] = True
        else:
            if account.urls:
                entry["urls"] = sorted(account.urls)
            if account.fingerprints:
                entry["key_fingerprints"] = sorted(account.fingerprints)
        published[account.uid] = entry
        last_created = max(last_created, created or "")
    return {"lastCreateTimestamp": last_created, "people_count": len(published), "people": published}


def _rosters(groups: Iterable[Group], counted: str, listed: str, *, left_out: str | None = None) -> dict[str, Any]:
    """The shape of the groups, services and auth files (`public_ldap_groups.rb`, `public_ldap_services.rb`,
    `public_ldap_authgroups.rb`): each group by name, in name order, with its uids sorted; but `left_out`."""
    entries: dict[str, Any] = {}
    counts: dict[str, int] = {}
    last = ""
    for group in sorted(groups, key=lambda group: group.name):
        if group.name == left_out:
            continue
        roster = sorted(group.members)
        last = max(last, group.modified)
        entries[group.name] = {
            "createTimestamp": group.created,
            "modifyTimestamp": group.modified,
            "modifiedBy": f"{group.modified_by} @ {group.modified}",
            "roster_count": len(roster),
            "roster": roster,
        }
        counts[group.name] = len(roster)
    return {"lastTimestamp": last, counted: len(entries), "roster_counts": counts, listed: entries}


def groups_file(groups: Iterable[Group]) -> dict[str, Any]:
    return _rosters(groups, "group_count", "groups")


def services_file(services: Iterable[Group]) -> dict[str, Any]:
    return _rosters(services, "service_count", "services", left_out=NOT_PUBLICISED)


def auth_file(auth: Iterable[Group]) -> dict[str, Any]:
    return _rosters(auth, "auth_count", "auth")


@dataclasses.dataclass(frozen=True)
class Committees:
    """What the projects file adds to a project group of the roster: which are PMCs, who chairs each committee that
    is no PMC, and each podling's status in the Incubator's register."""

    pmcs: frozenset[str]
    officers: Mapping[str, str]
    podlings: Mapping[str, str]


def committees_of(bodies: Iterable[Mapping[str, Any]], podlings: Iterable[roster.Podling]) -> Committees:
    """`bodies` as `GET /api/roster/bodies` lists them, and the register's podlings. Whimsy's `officer` is the chair
    of a committee that is no PMC - a board or a President's committee. An office is none: Whimsy's list of
    committees leaves the offices out (`Committee.parse_committee_info_nocache`)."""
    pmcs: set[str] = set()
    officers: dict[str, str] = {}
    for body in bodies:
        if body.get("kind") == Kind.PMC:
            pmcs.add(body["id"])
        elif body.get("kind") in _COMMITTEES and body.get("chair") is not None:
            officers[body["id"]] = body["chair"]
    return Committees(frozenset(pmcs), officers, {podling.id: podling.status for podling in podlings})


_COMMITTEES: Final = frozenset({Kind.BOARD_COMMITTEE, Kind.PRESIDENTS_COMMITTEE})


def projects_file(projects: Iterable[Group], committees: Committees) -> dict[str, Any]:
    """`public_ldap_projects.json` (`public_ldap_projects.rb`): each project group by name, in name order, with its
    members and owners sorted; `pmc` for a PMC's, `officer` for a group named after another body section 1 lists, and
    `podling` with the podling's status."""
    entries: dict[str, Any] = {}
    counts: dict[str, dict[str, int]] = {}
    last = ""
    for group in sorted(projects, key=lambda group: group.name):
        if group.name == NOT_PUBLICISED:
            continue
        members, owners = sorted(group.members), sorted(group.owners)
        last = max(last, group.modified)
        entry: dict[str, Any] = {
            "createTimestamp": group.created,
            "modifyTimestamp": group.modified,
            "modifiedBy": f"{group.modified_by} @ {group.modified}",
            "member_count": len(members),
            "owner_count": len(owners),
            "members": members,
            "owners": owners,
        }
        if group.name in committees.pmcs:
            entry["pmc"] = True
        if group.name in committees.officers:
            entry["officer"] = committees.officers[group.name]
        if group.name in committees.podlings:
            entry["podling"] = committees.podlings[group.name]
        entries[group.name] = entry
        counts[group.name] = {"members": len(members), "owners": len(owners)}
    return {"lastTimestamp": last, "project_count": len(entries), "roster_counts": counts, "projects": entries}


_COUNTS: Final = re.compile(r'\{\n *"members": (\d+),\n *"owners": (\d+)\n *\}')
"""A project's `roster_counts`, which Whimsy writes on one line (`Counts#to_json` in `public_ldap_projects.rb`)."""


def as_published(content: Mapping[str, Any]) -> bytes:
    """`content` as Whimsy writes a file, byte for byte: JSON indented by two, letters outside ASCII as themselves,
    a project's counts on one line, and a newline."""
    written = json.dumps(content, indent=2, ensure_ascii=False)
    return (_COUNTS.sub(r'{"members":\1,"owners":\2}', written) + "\n").encode("utf-8")


@dataclasses.dataclass(frozen=True)
class Published:
    """One file as served: what it holds, and since when it has held that."""

    content: bytes
    changed_at: datetime.datetime

    @property
    def etag(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


_PUBLISHED: Final[dict[str, Published]] = {}

_BUILDING: Final = LoopLock()
"""One build at a time: a build that waited on Secretary records would otherwise put back what a later one
replaced."""


def _kept() -> pathlib.Path:
    return config.get().state_dir_path / "public"


def load() -> None:
    """Read back the files the last builds kept, each with when it was written, as the app starts. A file not kept
    stays unbuilt."""
    for name in FILES:
        path = _kept() / name
        try:
            content = path.read_bytes()
            at = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.UTC)
        except FileNotFoundError:
            continue
        _PUBLISHED.setdefault(name, Published(content, at))


def _keep(name: str, content: bytes, at: datetime.datetime) -> None:
    """`content` written over the kept file `name` whole, never half, with `at` as its time."""
    _kept().mkdir(parents=True, exist_ok=True)
    path = _kept() / name
    partial = path.with_suffix(".partial")
    partial.write_bytes(content)
    stamp = at.timestamp()
    os.utime(partial, (stamp, stamp))
    partial.replace(path)


_BUILT: Final[dict[str, datetime.datetime]] = {}
"""When a build last made each file, changed or not, since the app started: a file read back at startup (`load`) and
not built since has none."""


def served(name: str) -> Published | None:
    """The file `name` as the last build that made it left it; None for one never built."""
    return _PUBLISHED.get(name)


def built(name: str) -> datetime.datetime | None:
    """When a build last made the file `name`, whether or not what it holds changed; None where none has since the
    app started. A file whose source cannot be read keeps its last build's time, and grows old."""
    return _BUILT.get(name)


def _publish(name: str, content: Mapping[str, Any], at: datetime.datetime) -> None:
    _BUILT[name] = at
    written = as_published(content)
    held = _PUBLISHED.get(name)
    if held is None or held.content != written:
        _PUBLISHED[name] = Published(written, at)
        try:
            _keep(name, written, at)
        except OSError as ex:
            _LOGGER.error("public files: %s could not be kept, a restart serves it unbuilt: %s", name, ex)


async def _names() -> Mapping[str, str] | None:
    try:
        return await secretary_records.public_names()
    except (RefusedError, UnavailableError) as ex:
        _LOGGER.warning("public files: Secretary records gave no public names, %s is left as it was: %s", PEOPLE, ex)
        return None


async def _committees() -> Committees | None:
    try:
        bodies = (await roster.current_bodies())["bodies"]
        return committees_of(bodies, await roster.podlings())
    except (RefusedError, UnavailableError) as ex:
        _LOGGER.warning("public files: the roster could not be read, %s is left as it was: %s", PROJECTS, ex)
        return None


def _found(name: str, entries: Sequence[object]) -> bool:
    """Whether a reading found anything for `name`: one that found nothing leaves the file as it was, as Whimsy's
    generators do ("No results retrieved, output not created") - but for the groups file, which has no such guard."""
    if entries or name == GROUPS:
        return True
    _LOGGER.error("public files: LDAP answered nothing for %s, which is left as it was", name)
    return False


async def build() -> None:
    """Read LDAP and build the five files again, one build at a time; a file that holds what it held keeps when it
    changed. Where LDAP cannot be read, every file is left as it was; where Secretary records or the roster cannot, or
    the reading finds nothing for it, the file it feeds."""
    if not config.get().is_ldap_configured():
        return
    async with _BUILDING:
        at = datetime.datetime.now(datetime.UTC)
        try:
            found = await read()
        except (bonsai.LDAPError, OSError) as ex:
            _LOGGER.error("public files: LDAP could not be read, every file is left as it was: %s", ex)
            return
        _publish(GROUPS, groups_file(found.groups), at)
        if _found(SERVICES, found.services):
            _publish(SERVICES, services_file(found.services), at)
        if _found(AUTH, found.auth):
            _publish(AUTH, auth_file(found.auth), at)
        if _found(PEOPLE, found.accounts) and (names := await _names()) is not None:
            _publish(PEOPLE, people_file(found.accounts, names), at)
        if _found(PROJECTS, found.projects) and (committees := await _committees()) is not None:
            _publish(PROJECTS, projects_file(found.projects, committees), at)


def forget() -> None:
    """Drop every file built from memory, as a restart would before `load`. For tests."""
    _PUBLISHED.clear()
    _BUILT.clear()
