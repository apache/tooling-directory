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

"""What LDAP says of itself that does not hold together: the parts of Whimsy's consistency pages that
need nothing but LDAP and the roster's record.

- A project group with no body (Whimsy's roster/other): not a current body's group, nor an incubating
  podling's. Each is said to be the group of an ended body, of a graduated, retired or renamed podling,
  or of nothing known.
- The committers group (Whimsy's secretary/ldap-check): a project group's owners and members who are
  not in it, accounts that are not in it and members of it with no account, and the unix group against
  the role group.
- Banned accounts (Whimsy's secretary/ldap-check-banned): an account whose asf-banned and login shell
  disagree, and a banned or closed account still in a group this reads.

It runs with the daily comparison (`drift.compare`), and like it reports and changes nothing. What it
reads of an account it reads with a search of its own, not through `app.directory.ldap.People`, which
BAT's roster shares. See docs/directory-service.md.
"""

from __future__ import annotations

import dataclasses
import datetime
from typing import TYPE_CHECKING, Any, Final, Protocol

import bonsai

from app.directory import audit, dns, ldap

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from app.roster.client import Body

# Where Whimsy reads the committers, in lib/whimsy/asf/ldap.rb: `ASF::Group['committers']` under
# `ASF::Group`'s base, a posixGroup whose `memberUid` is each uid, and the role group under
# `ASF::Committer`'s `@role_base`, a groupOfNames whose `member` is each person's dn, which Whimsy keeps
# in step with the first "for now".
COMMITTERS: Final[str] = "cn=committers,ou=groups,dc=apache,dc=org"
ROLE_COMMITTERS: Final[str] = "cn=committers,ou=role,ou=groups,dc=apache,dc=org"

NO_LOGIN: Final[tuple[str, ...]] = ("/bin/false", "bin/nologin", "bin/no-cla")
"""A login shell that lets nobody in, as Whimsy's `ASF::Person#nologin?` reads it: one that holds any of
these, so that /usr/bin/false and /usr/sbin/nologin are among them. No shell at all is one too."""


class Podling(Protocol):
    """A podling as a group with no body is read against it: its id, which is its LDAP project group's
    name, the ids it was filed under before, its status and its name. The roster client's `Podling` is one."""

    @property
    def id(self) -> str: ...

    @property
    def aliases(self) -> tuple[str, ...]: ...

    @property
    def status(self) -> str: ...

    @property
    def name(self) -> str: ...


@dataclasses.dataclass(frozen=True)
class Account:
    """An account's two locks, as LDAP holds them: `asf-banned`, and the login shell."""

    uid: str
    banned_as: str | None = None
    """`asf-banned` as written, None where it is absent. `yes` is banned; anything else is a mistake."""
    shell: str | None = None

    @property
    def banned(self) -> bool:
        return self.banned_as == "yes"

    @property
    def no_login(self) -> bool:
        return self.shell is None or any(shell in self.shell for shell in NO_LOGIN)

    @property
    def closed(self) -> bool:
        """Banned, or let in by no shell: Whimsy's `inactive?`."""
        return self.banned or self.no_login


@dataclasses.dataclass(frozen=True)
class Read:
    """What this asks LDAP, as it answered."""

    projects: Mapping[str, audit.Group]
    """Every group under ou=project, by dn."""
    services: Mapping[str, audit.Group]
    """cn=pmc-chairs and cn=board, by dn."""
    committers: frozenset[str]
    role_committers: frozenset[str] | None
    """None where there is no role group: Whimsy keeps it only "for now", and asks first."""
    accounts: Mapping[str, Account]


@dataclasses.dataclass(frozen=True)
class NoBody:
    group: str
    """The group's cn."""
    was: str
    """`ended`, `merged`, `graduated`, `retired`, `renamed`, or `unknown`."""
    name: str | None = None
    """The body's or the podling's name, where there is one."""
    now: str | None = None
    """What it became: the body an ended one merged into, or the podling's name now."""


@dataclasses.dataclass(frozen=True)
class Outside:
    """A project group's people who are not committers."""

    group: str
    uids: list[str]


@dataclasses.dataclass(frozen=True)
class Closed:
    """A banned or closed account that still says something wrong, or an open one whose `asf-banned` is
    set to something that bans nothing."""

    uid: str
    banned_as: str | None
    shell: str | None
    banned: bool
    no_login: bool
    groups: list[str]
    """The groups it is still in, a project group's cn followed by `(owner)` where it owns it."""


@dataclasses.dataclass(frozen=True)
class Report:
    checked_at: datetime.datetime
    no_body: list[NoBody]
    outside: list[Outside]
    not_committers: list[str]
    """Accounts that can log in and are not in the committers group."""
    no_account: list[str]
    """Members of the committers group with no account."""
    role_group: bool
    role_only: list[str]
    unix_only: list[str]
    """Accounts in the unix group and not the role group: not the ones in `no_account`, said there."""
    closed: list[Closed]
    """Accounts whose two locks disagree, or that are closed and still in a group."""
    closed_count: int
    """Every closed account - banned, or let in by no shell - the closed ones above among them."""

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self) | {"checked_at": self.checked_at.isoformat()}


def _cn(dn: str) -> str:
    return dn.split(",", 1)[0].removeprefix("cn=")


def _ended(dn: str, bodies: Iterable[Body]) -> NoBody | None:
    """The ended body this was the group of - the one that ended last, where two had its name."""
    ended = [body for body in bodies if not body.current and dn in dns.project_dns(body)]
    if not ended:
        return None
    body = max(ended, key=lambda body: str(body.retired))
    if body.merged_into is None:
        return NoBody(_cn(dn), "ended", body.name)
    return NoBody(_cn(dn), "merged", body.name, body.merged_into)


def _podling(cn: str, podlings: Iterable[Podling]) -> NoBody | None:
    for podling in podlings:
        if podling.id == cn:
            return NoBody(cn, podling.status, podling.name)
    for podling in podlings:
        if cn in podling.aliases:
            return NoBody(cn, "renamed", None, podling.name)
    return None


def without_a_body(bodies: Mapping[str, Body], podlings: Iterable[Podling], projects: Iterable[str]) -> list[NoBody]:
    """Each project group that is not a current body's, under any name it may have, nor an incubating
    podling's - with what it was the group of, where anything says."""
    podlings = list(podlings)
    current = {dn for body in bodies.values() if body.current for dn in dns.project_dns(body)}
    incubating = {podling.id for podling in podlings if podling.status == "current"}
    found = []
    for dn in sorted(projects):
        cn = _cn(dn)
        if dn in current or cn in incubating:
            continue
        found.append(_ended(dn, bodies.values()) or _podling(cn, podlings) or NoBody(cn, "unknown"))
    return found


def _in_groups(read: Read) -> dict[str, list[str]]:
    """Every group each uid is in, by uid."""
    found: dict[str, list[str]] = {}
    groups = [(_cn(dn), group) for dn, group in sorted(read.projects.items())]
    groups += [(_cn(dn), group) for dn, group in sorted(read.services.items())]
    for cn, group in groups:
        for uid in group.members:
            found.setdefault(uid, []).append(cn)
        for uid in group.owners:
            found.setdefault(uid, []).append(f"{cn} (owner)")
    for uid in read.committers:
        found.setdefault(uid, []).append("committers")
    for uid in read.role_committers or ():
        found.setdefault(uid, []).append("committers (role)")
    return found


def closed_accounts(read: Read) -> list[Closed]:
    """Each banned or closed account whose two locks disagree, or that is still in a group; and each open
    account whose `asf-banned` bans nothing, which is in its groups as it should be."""
    in_groups = _in_groups(read)
    found = []
    for uid, account in sorted(read.accounts.items()):
        if not account.closed:
            if account.banned_as is not None:
                found.append(Closed(uid, account.banned_as, account.shell, False, False, []))
            continue
        groups = in_groups.get(uid, [])
        if account.banned == account.no_login and not groups:
            continue
        found.append(Closed(uid, account.banned_as, account.shell, account.banned, account.no_login, groups))
    return found


def report(bodies: Mapping[str, Body], podlings: Iterable[Podling], read: Read) -> Report:
    """Every finding, from what LDAP answered."""
    committers, accounts = read.committers, read.accounts
    outside = [
        Outside(_cn(dn), sorted((group.members | group.owners) - committers))
        for dn, group in sorted(read.projects.items())
        if (group.members | group.owners) - committers
    ]
    role = read.role_committers
    return Report(
        checked_at=datetime.datetime.now(datetime.UTC),
        no_body=without_a_body(bodies, podlings, read.projects),
        outside=outside,
        not_committers=sorted(uid for uid, account in accounts.items() if uid not in committers and not account.closed),
        no_account=sorted(committers - accounts.keys()),
        role_group=role is not None,
        role_only=sorted(role - committers) if role is not None else [],
        unix_only=sorted((committers - role) & accounts.keys()) if role is not None else [],
        closed=closed_accounts(read),
        closed_count=sum(1 for account in accounts.values() if account.closed),
    )


def _first(entry: Any, attribute: str) -> str | None:
    values = entry.get(attribute)
    return str(values[0]) if values else None


async def _groups(conn: ldap.Connection, parent: str, filter_exp: str) -> dict[str, audit.Group]:
    found = {}
    for entry in await conn.search(parent, filter_exp, ["cn", "member", "owner"]):
        cn = _first(entry, "cn")
        if cn is None:
            continue
        found[f"cn={cn.lower()},{parent}"] = audit.Group(
            members=frozenset(ldap.uid_of(str(dn)) for dn in entry.get("member", [])),
            owners=frozenset(ldap.uid_of(str(dn)) for dn in entry.get("owner", [])),
        )
    return found


async def _entry(conn: ldap.Connection, dn: str, attribute: str) -> list[str] | None:
    """One attribute's values on the entry at `dn`, or None where there is no such entry."""
    try:
        found = await conn.search(dn, "(objectClass=*)", [attribute])
    except bonsai.NoSuchObjectError:
        return None
    return [str(value) for value in found[0].get(attribute, [])] if found else None


async def read() -> Read:
    """Read what the reports ask of LDAP, on one connection."""
    async with ldap.connect() as conn:
        projects = await _groups(conn, dns.PROJECTS, "cn=*")
        services = await _groups(conn, audit.SERVICES, "(|(cn=pmc-chairs)(cn=board))")
        unix = await _entry(conn, COMMITTERS, "memberUid")
        if unix is None:
            raise LookupError(f"no {COMMITTERS}")
        role = await _entry(conn, ROLE_COMMITTERS, "member")
        people = await conn.search(audit.PEOPLE, "(uid=*)", ["uid", "asf-banned", "loginShell"])
    accounts = {}
    for entry in people:
        uid = _first(entry, "uid")
        if uid is not None:
            accounts[uid] = Account(uid, _first(entry, "asf-banned"), _first(entry, "loginShell"))
    return Read(
        projects=projects,
        services=services,
        committers=frozenset(unix),
        role_committers=frozenset(ldap.uid_of(dn) for dn in role) if role is not None else None,
        accounts=accounts,
    )
