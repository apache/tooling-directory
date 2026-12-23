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

"""Who a uid is: the directory's answer, read from LDAP and kept in memory.

Everything else asks here rather than reading LDAP itself - BAT's roster for every account's name and
addresses, a route for a group's members. The people are read whole once, and after that one at a
time as LDAP's change events name them (`refresh_person`); a full read again catches up on whatever
an event missed. Until the first read nobody is known, and `known` says so rather than answering an
empty directory. Without LDAP configured there is nothing to read and nobody to know, which is an
answer: tests and an instance in development run that way.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
import unicodedata
from typing import TYPE_CHECKING, Final

import bonsai
from asfauthz.quart.service_http import UnavailableError

from app import config
from app.directory import ldap, service
from app.loop_lock import LoopLock

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from app.directory.tables import AccountCreated

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


class NotReadError(UnavailableError):
    """LDAP is configured and has not been read yet: nobody can be said to be unknown. The route answers it
    503, so it is the shared `UnavailableError`: a caller that gets past a directory that does not answer
    gets past this one too, whichever way it asked."""


@dataclasses.dataclass(frozen=True)
class Person:
    """An account as the directory knows it: the uid, the public name LDAP has, and the addresses."""

    uid: str
    name: str | None
    mail: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {"uid": self.uid, "name": self.name, "mail": list(self.mail)}


@dataclasses.dataclass(frozen=True)
class Changed:
    """A person as they were and as they are now; None for one who did not exist, or no longer does."""

    uid: str
    before: Person | None
    after: Person | None


@dataclasses.dataclass(frozen=True)
class Created:
    """When an account was made, and who says so."""

    stamp: str
    """In LDAP's generalized time, as the source writes it: `20060414170210Z`."""
    day: datetime.date
    """The day `stamp` falls on, in UTC."""
    source: str
    """`ldap` for LDAP's `createTimestamp`; otherwise the source of the correction answered before it
    (`AccountCreated.source`)."""

    @property
    def known(self) -> bool:
        """Whether the day is when the account was made: not LDAP's `NOT_WHEN_MADE`, which it gives accounts that
        were made earlier."""
        return not (self.source == "ldap" and self.day == NOT_WHEN_MADE)


def _created(uid: str, stamp: str | None, corrections: Mapping[str, AccountCreated]) -> Created | None:
    """When the account `uid` was made: its correction where the directory has one, else what LDAP says (`stamp`);
    None where neither gives a stamp that can be read."""
    corrected = corrections.get(uid)
    if corrected is not None and (day := ldap.day_of(corrected.stamp, uid)) is not None:
        return Created(corrected.stamp, day, corrected.source)
    if stamp is not None and (day := ldap.day_of(stamp, uid)) is not None:
        return Created(stamp, day, "ldap")
    return None


@dataclasses.dataclass
class _Cache:
    people: dict[str, Person] | None = None
    """Every account by uid, or None before the first read."""
    created: dict[str, Created] = dataclasses.field(default_factory=dict)
    """When each account was made, by uid, for every account LDAP or a correction dates. Read with `people`,
    and kept beside it rather than in `Person`, which is what `GET /api/directory/people` serves."""
    corrections: Mapping[str, AccountCreated] = dataclasses.field(default_factory=dict)
    """The creation dates answered before LDAP's (`read_corrections`); none until they are read."""
    read_at: datetime.datetime | None = None
    """When the last reading of every account that succeeded began, in UTC; None before the first."""
    restored: Mapping[str, Person] | None = None
    """Every account as the last run of the directory read it (`restore`), for the first reading to compare with; None
    once it has, or where no run read them before."""


_CACHE: Final = _Cache()

_LOCK: Final = LoopLock()
"""One reading of LDAP at a time: a full read finishing after a newer reading of one account would put
the older back."""


def _configured() -> bool:
    return config.get().is_ldap_configured()


def last_reading() -> tuple[datetime.datetime, int] | None:
    """When the directory last read every account in LDAP, and how many accounts it knows now - a change event
    since may have added one; None before the first reading. For the server status page, which names nobody."""
    if _CACHE.people is None or _CACHE.read_at is None:
        return None
    return _CACHE.read_at, len(_CACHE.people)


def known() -> Mapping[str, Person]:
    """Every account by uid. Raises `NotReadError` while LDAP is configured and not read yet."""
    if not _configured():
        return {}
    if _CACHE.people is None:
        raise NotReadError("the directory has not read LDAP yet")
    return _CACHE.people


def as_read() -> Mapping[str, Person] | None:
    """Every account by uid as LDAP was last read; None before the first reading, and without LDAP, where nobody was
    read."""
    return _CACHE.people if _configured() else None


async def read() -> Mapping[str, Person]:
    """Every account by uid, reading LDAP first where it has not been read yet."""
    if _configured() and _CACHE.people is None:
        await refresh()
    return known()


def find(uid: str) -> Person | None:
    return known().get(uid)


SEARCHED_AT_ONCE: Final[int] = 50
"""The most accounts one search answers: a reader narrows a search that finds more."""


def _folded(text: str) -> str:
    """`text` as a search compares it: without case, and without the marks on its letters, so that `zoe`
    finds `Zoë` and `angstrom` finds `Ångström`."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


@dataclasses.dataclass
class _Folded:
    of: Mapping[str, Person] | None = None
    """The accounts `rows` was folded from: the cache is replaced, never changed in place, so another mapping is
    another reading."""
    rows: list[tuple[str, str, Person]] = dataclasses.field(default_factory=list)
    """Each account's uid and name, folded (`_folded`), beside it."""


_FOLDED: Final = _Folded()


def _folded_accounts() -> list[tuple[str, str, Person]]:
    """Every account, folded once per reading rather than once per search: folding twelve thousand names takes
    longer than a search may hold the event loop."""
    every = known()
    if _FOLDED.of is not every:
        _FOLDED.rows = [(_folded(person.uid), _folded(person.name or ""), person) for person in every.values()]
        _FOLDED.of = every
    return _FOLDED.rows


def search(term: str) -> list[Person]:
    """The accounts whose uid or public name holds `term`, folded (`_folded`), at most `SEARCHED_AT_ONCE`: uids that
    start with it first - the account the term is the uid of among them, and first in uid order - then names with a
    word that does, then the rest, each in uid order. None for a term of fewer than two letters, which would find
    nearly everybody. Raises `NotReadError` as `known` does."""
    wanted = _folded(term.strip())
    if len(wanted) < 2:
        return []

    def rank(uid: str, name: str) -> int | None:
        if uid.startswith(wanted):
            return 0
        if any(word.startswith(wanted) for word in name.split()):
            return 1
        if wanted in uid or wanted in name:
            return 2
        return None

    ranked = sorted(
        (found, person.uid, person)
        for uid, name, person in _folded_accounts()
        if (found := rank(uid, name)) is not None
    )
    return [person for _, _, person in ranked[:SEARCHED_AT_ONCE]]


NOT_WHEN_MADE: Final = datetime.date(2009, 5, 19)
"""A day LDAP gives as created to accounts that were not made on it. The directory answers a correction before it
(`AccountCreated`), and an account it has none for as undated."""


@dataclasses.dataclass(frozen=True)
class AccountsCreated:
    """Who got an account in a period, as one reading of every account in LDAP says."""

    days: Mapping[str, datetime.date]
    """Each account LDAP created in the period, by uid in uid order, with the day in UTC."""
    undated: int
    """How many accounts have no creation date the directory can give, made whenever - none from LDAP or a
    correction, or `NOT_WHEN_MADE` uncorrected: none of them is in `days`, so a caller says that many may be
    missing rather than that nobody else arrived."""
    as_of: datetime.datetime
    """When the reading began, in UTC. A reading that failed since leaves this one, and its age, in place."""

    def covers(self, _start: datetime.date | None, end: datetime.date) -> bool:
        """Whether the reading spans a period that ends on `end`: only where `end` had ended, in UTC, before
        the reading began. A period ending on the day of the reading or after it is not covered, since an
        account made later that day is not in the reading."""
        return end < self.as_of.date()


def accounts_created(since: datetime.date, until: datetime.date) -> AccountsCreated | None:
    """The accounts LDAP created from `since` to `until`, both days included, as the last reading of every
    account has them; `AccountsCreated.covers` says whether that reading spans the period.

    None where the directory cannot say who arrived: LDAP is not configured, or it gave no account a creation
    date at all - a search that `createTimestamp` was not answered to, or a reading that found no account.
    Raises `NotReadError` while LDAP is configured and not read yet, and `ValueError` where `since` is after
    `until`.

    An account dated by a correction is answered on that day (`Created`); one LDAP dates `NOT_WHEN_MADE` with
    no correction is undated."""
    if since > until:
        raise ValueError(f"a period from {since} to {until} ends before it starts")
    if not _configured():
        return None
    if _CACHE.people is None or _CACHE.read_at is None:
        raise NotReadError("the directory has not read LDAP yet")
    if not _CACHE.created:
        return None
    dated = {uid: created.day for uid, created in _CACHE.created.items() if created.known}
    return AccountsCreated(
        days={uid: day for uid, day in sorted(dated.items()) if since <= day <= until},
        undated=len(_CACHE.people.keys() - dated.keys()),
        as_of=_CACHE.read_at,
    )


def stamp_of(uid: str, stamp: str | None) -> str | None:
    """When the account `uid` was made, as Whimsy publishes it: its correction's stamp where the directory has one,
    and otherwise `stamp`, what LDAP says, as LDAP writes it - whether or not a day can be read from it."""
    corrected = _CACHE.corrections.get(uid)
    return corrected.stamp if corrected is not None else stamp


async def read_corrections() -> None:
    """Read the creation dates answered before LDAP's (`service.get_accounts_created`). Once, as the app starts
    and before it first reads LDAP: only a migration changes them."""
    _CACHE.corrections = await service.get_accounts_created()


def _changes(before: Mapping[str, Person], after: Mapping[str, Person]) -> list[Changed]:
    return [
        Changed(uid, before.get(uid), after.get(uid))
        for uid in sorted(before.keys() | after.keys())
        if before.get(uid) != after.get(uid)
    ]


async def refresh() -> list[Changed]:
    """Read every account again, and answer who changed since the last read - since the last run's, on the first after a
    restart (`restore`), and nobody on the first ever."""
    if not _configured():
        return []
    async with _LOCK:
        started = datetime.datetime.now(datetime.UTC)
        accounts = await ldap.retrieve_all_people()
        read = {person.uid: person for person, _ in accounts}
        previous = _CACHE.people if _CACHE.people is not None else _CACHE.restored
        _CACHE.people, _CACHE.restored = read, None
        dated = ((person.uid, _created(person.uid, stamp, _CACHE.corrections)) for person, stamp in accounts)
        _CACHE.created = {uid: created for uid, created in dated if created is not None}
        _CACHE.read_at = started
    _LOGGER.info("directory: read %d people", len(read))
    return [] if previous is None else _changes(previous, read)


async def refresh_person(uid: str) -> Changed | None:
    """Read one account again, as an LDAP change event names it, and answer how it changed. Before the
    first full read there is nothing to compare with, and the event is left to that read."""
    if not _configured():
        return None
    async with _LOCK:
        people = _CACHE.people
        if people is None:
            return None
        async with ldap.connect() as conn:
            entry = await ldap.People.find_one(f"uid={ldap.escaped(uid)}", conn)
        after = entry.person() if entry is not None else None
        # LDAP matches a uid whatever its case, and an event may name it in another case than it is kept under
        uid = after.uid if after is not None else next((held for held in people if held.lower() == uid.lower()), uid)
        created = (
            _created(uid, entry.created(), _CACHE.corrections) if entry is not None and after is not None else None
        )
        # new mappings rather than changes to the ones a reader may be walking
        if _CACHE.created.get(uid) != created:
            _CACHE.created = _with(_CACHE.created, uid, created)
        before = people.get(uid)
        if before == after:
            return None
        _CACHE.people = _with(people, uid, after)
        return Changed(uid, before, after)


def _with[T](mapping: Mapping[str, T], uid: str, value: T | None) -> dict[str, T]:
    """`mapping` with `uid` holding `value`, or without `uid` where `value` is None."""
    return {u: v for u, v in mapping.items() if u != uid} | ({uid: value} if value is not None else {})


ADMIN_GROUPS: Final[tuple[str, ...]] = ("infrastructure-root", "tooling")
"""The LDAP service groups whose members are admins: of BAT, and of the directory where it runs alone
(`app.directory.roles`)."""

ASKED_SERVICES: Final[tuple[str, ...]] = ("board", *ADMIN_GROUPS)
"""The service groups whose members the directory answers (`group_members`): the ones BAT core asks for, to
seat the board's directors and BAT's admins. No reader is served them (`ROSTER_SERVICES`)."""


def asked_service(group: str) -> str:
    """`group`, where it is one of the service groups the directory answers the members of (`ASKED_SERVICES`);
    `ValueError` for any other."""
    if group not in ASKED_SERVICES:
        raise ValueError(f"the directory answers the members of {', '.join(ASKED_SERVICES)}, not of {group!r}")
    return group


async def group_members(group: str) -> Sequence[str]:
    """The uids in one of the service groups BAT core asks for (`asked_service`), and `UnavailableError` where
    there is no LDAP or no such group in it."""
    asked_service(group)
    if not _configured():
        raise UnavailableError("no LDAP is configured")
    try:
        async with ldap.connect() as conn:
            found = await ldap.Service.find_one(f"cn={ldap.escaped(group)}", conn)
    except (bonsai.LDAPError, OSError) as ex:
        _LOGGER.error("directory: cannot read the members of service group %s: %s", group, ex)
        raise UnavailableError("LDAP cannot be read just now") from ex
    if found is None:
        raise UnavailableError(f"LDAP has no service group '{group}'")
    return found.member_uids


async def project_members(cn: str) -> Sequence[str] | None:
    """The uids in a project group, a podling's included; None where there is no such group, and
    `UnavailableError` where there is no LDAP or it cannot be read."""
    if not _configured():
        raise UnavailableError("no LDAP is configured")
    try:
        async with ldap.connect() as conn:
            group = await ldap.Project.find_one(f"cn={ldap.escaped(cn)}", conn)
    except (bonsai.LDAPError, OSError) as ex:
        _LOGGER.error("directory: cannot read the members of project group %s: %s", cn, ex)
        raise UnavailableError("LDAP cannot be read just now") from ex
    return None if group is None else group.member_uids


ROSTER_SERVICES: Final[tuple[str, ...]] = ("board", "pmc-chairs")
"""The service groups the directory squares with the roster, and so the only ones it answers for one
account: the rest of ou=groups,ou=services - cn=infrastructure-root among them - are not served to a
reader by anything in BAT, and BAT's own credentials are what would read them."""


@dataclasses.dataclass(frozen=True)
class Groups:
    """The LDAP groups an account is in: each project group by cn, with whether the account is among its
    owners, and of the service groups only those in `ROSTER_SERVICES`."""

    uid: str
    projects: tuple[tuple[str, bool], ...]
    services: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "uid": self.uid,
            "projects": [{"cn": cn, "owner": owner} for cn, owner in self.projects],
            "services": list(self.services),
        }


def _cn(entry: Mapping[str, Sequence[object]]) -> str | None:
    value = entry.get("cn")
    return str(value[0]) if value else None


async def groups_of(uid: str) -> Groups:
    """The groups `uid` is in, each in cn order, read from LDAP as asked: unlike the accounts, nothing
    keeps them in memory. The service groups are asked for by name, and held to the names again after."""
    dn = f"uid={ldap.escaped(uid)},{ldap.People.base()}"
    named = "".join(f"(cn={cn})" for cn in ROSTER_SERVICES)
    async with ldap.connect() as conn:
        projects = await conn.search(ldap.Project.base(), f"(|(member={dn})(owner={dn}))", ["cn", "owner"])
        services = await conn.search(ldap.Service.base(), f"(&(member={dn})(|{named}))", ["cn"])
    owns = {
        cn: any(ldap.uid_of(str(owner)) == uid for owner in entry.get("owner") or [])
        for entry in projects
        if (cn := _cn(entry)) is not None
    }
    return Groups(
        uid=uid,
        projects=tuple(sorted(owns.items())),
        services=tuple(sorted(cn for entry in services if (cn := _cn(entry)) in ROSTER_SERVICES)),
    )


def restore(people: Mapping[str, Person]) -> None:
    """At startup, every account as the last run read it: the first reading compares with it, and answers what changed
    while the directory was stopped. Nobody is known from it: it may be days old."""
    _CACHE.restored = people or None


def forget() -> None:
    """Drop what was read, as a restart would. For tests."""
    _CACHE.people = None
    _CACHE.restored = None
    _CACHE.created = {}
    _CACHE.corrections = {}
    _CACHE.read_at = None
