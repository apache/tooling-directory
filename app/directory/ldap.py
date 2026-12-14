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

from __future__ import annotations

import abc
import asyncio
import contextlib
import datetime
import logging
import re
from typing import TYPE_CHECKING, Any, Final, TypeVar, cast, override

import bonsai
import pydantic
from asfauthz.quart import optional
from bonsai import LDAPEntry, LDAPModOp, LDAPSearchScope
from bonsai.asyncio import AIOLDAPConnection
from bonsai.ldapconnection import BaseLDAPConnection

from app import config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

    from app.directory.people import Person

_LOGGER = logging.getLogger(__name__)

B = TypeVar("B", bound="Base")

TIMEOUT_SECONDS: Final = 60.0
"""How long the bind, a search or a write may wait for the server before it fails.

It does not bound the TCP connect or the TLS handshake. libldap makes both synchronously when
the bind is sent, and bonsai holds the GIL meanwhile (`binding` in `ldapconnectiter.c`), so a
directory that accepts a connection and never completes the handshake stops the whole process
for as long as it lasts - as it did under `asfpy.aioldap`, which made the same call."""

# The handshake is synchronous because bonsai's asynchronous connect has a GnuTLS bug (bonsai
# issues #25 and #69), and production's libldap is built against GnuTLS. bonsai reads the flag
# from a thread of its own after `client.connect()` returns, so it is set once for the process
# rather than around each connect - reset on the way out of `connect`, it is reset before it is read.
bonsai.set_connect_async(False)

_RECHECK_SECONDS: Final = 0.05
"""How often a wait asks libldap again although nothing has arrived to read."""


class _ReadableConnection(AIOLDAPConnection):
    """bonsai's asyncio connection, waiting for the socket to be readable rather than writable too.

    bonsai's own `_ready` and `_poll` register the socket for writing as well as reading, and a
    connected socket is nearly always writable, so they spin a core for as long as the server takes
    to answer (`bonsai/asyncio/aioconnection.py`). That writable registration is also what made
    them ask libldap at once. A socket with nothing to read does not mean libldap has no result:
    it reads ahead, and TLS keeps decrypted data of its own. So a wait asks once straight away,
    then whenever the socket is readable, and every `_RECHECK_SECONDS` regardless.

    Everything stays on the event loop. Running a synchronous connection in a worker thread instead
    holds the GIL while it opens, and a cancelled request then closes the handle under a thread
    still waiting on it, which crashes the interpreter (`tests/directory/test_ldap.py`).

    libldap sends a request in one blocking call, so a write larger than the socket buffer holds
    the loop until the server has read it.

    One wait at a time: a socket has one reader callback, so a second operation started before the
    first has its answer would take the first one's wait. `Connection` serialises them.
    """

    def __init__(self, client: bonsai.LDAPClient, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._reading: int | None = None
        """The descriptor the reader is registered on - the socket can be gone by the time the
        wait ends, so it is not asked again."""
        self._recheck: asyncio.TimerHandle | None = None
        super().__init__(client, loop)

    def _stop_waiting(self) -> None:
        if self._reading is not None:
            self._loop.remove_reader(self._reading)
            self._reading = None
        if self._recheck is not None:
            self._recheck.cancel()
            self._recheck = None

    @override
    def _ready(self, msg_id: int, fut: asyncio.Future[Any]) -> None:
        self._stop_waiting()
        if fut.done():
            return
        try:
            result = BaseLDAPConnection.get_result(self, msg_id)
        except bonsai.LDAPError as exc:
            fut.set_exception(exc)
            return
        if result is None:
            fd: int = self.fileno()
            self._loop.add_reader(fd, self._ready, msg_id, fut)
            self._reading = fd
            self._recheck = self._loop.call_later(_RECHECK_SECONDS, self._ready, msg_id, fut)
        else:
            fut.set_result(result)

    @override
    async def _poll(self, msg_id: int, timeout: float | None = None) -> Any:
        fut = self._loop.create_future()
        self._ready(msg_id, fut)
        try:
            return await asyncio.wait_for(fut, timeout)
        except BaseException:
            if self.closed and (fut.cancelled() or not fut.done()):
                # An open that never finished: bonsai holds it queued on the connection, in a cycle
                # the collector cannot see, so neither `close` nor garbage collection frees the
                # socket. Abandoning it takes it off the queue. One the server answered with an
                # error is off it already, and abandoning that raises SystemError over the answer.
                with contextlib.suppress(bonsai.LDAPError):
                    self.abandon(msg_id)
            raise
        finally:
            self._stop_waiting()

    # In dev mode no write leaves here, whoever holds the connection. `add`, `delete` - which `LDAPEntry.delete` asks -
    # and `modify_password` are refused. `LDAPEntry.modify` and `.rename` send from the entry and only then ask the
    # connection for the answer, so they are stopped where the entry comes from: `search` answers each one bound to no
    # connection, and `paged_search` and `virtual_list_search`, whose entries bonsai binds in C, are refused. An entry
    # given its connection back (`entry.connection = ...`) is past all of this; nothing here does that.
    @override
    async def search(self, *args: Any, **kwargs: Any) -> list[LDAPEntry]:
        found = await super().search(*args, **kwargs)
        return [_unbound(entry) for entry in found] if config.get().base.dev_mode else found

    @override
    def paged_search(self, *args: Any, **kwargs: Any) -> Any:
        _bound_in_dev_mode("paged_search")
        return super().paged_search(*args, **kwargs)

    @override
    def virtual_list_search(self, *args: Any, **kwargs: Any) -> Any:
        _bound_in_dev_mode("virtual_list_search")
        return super().virtual_list_search(*args, **kwargs)

    @override
    def add(self, entry: LDAPEntry, timeout: float | None = None) -> Any:
        _refused_in_dev_mode("add", entry.dn)
        return super().add(entry, timeout)

    @override
    def delete(self, dname: str | bonsai.LDAPDN, timeout: float | None = None, recursive: bool = False) -> Any:
        _refused_in_dev_mode("delete", dname)
        return super().delete(dname, timeout, recursive)

    @override
    def modify_password(
        self,
        user: str | bonsai.LDAPDN | None = None,
        new_password: str | None = None,
        old_password: str | None = None,
        timeout: float | None = None,
    ) -> Any:
        _refused_in_dev_mode("modify_password", user)
        return super().modify_password(user, new_password, old_password, timeout)


class NotWrittenError(RuntimeError):
    """A write refused because the instance runs in `dev_mode`: the only LDAP there is to write to is the
    Foundation's, which a dev instance reads and never changes."""


def _refused_in_dev_mode(operation: str, dn: object) -> None:
    if config.get().base.dev_mode:
        raise NotWrittenError(f"dev mode writes no LDAP: {operation} of {dn} not sent")


def _bound_in_dev_mode(operation: str) -> None:
    if config.get().base.dev_mode:
        raise NotWrittenError(f"dev mode writes no LDAP: {operation} answers entries a write could be sent from")


class Connection:
    """An open LDAP connection, every operation on it bounded by `TIMEOUT_SECONDS`, one at a time. Every write the
    directory makes goes through `add` and `modify` here, which refuse it in `dev_mode`. In `dev_mode` an entry `search`
    answers is bound to no connection (`_ReadableConnection.search`), so that a write asked of the entry itself -
    `modify`, `rename`, `delete` - has nothing to send it, and raises."""

    def __init__(self, conn: _ReadableConnection) -> None:
        self._conn = conn
        self._one_at_a_time = asyncio.Lock()

    async def search(
        self, base: str, filter_exp: str | None, attrlist: list[str], *, one_level: bool = False
    ) -> list[LDAPEntry]:
        """The entries under `base` that `filter_exp` matches, at any depth; with `one_level`, only those directly
        under it, as Whimsy reads a group base (`ASF.search_one`)."""
        scope = LDAPSearchScope.ONELEVEL if one_level else LDAPSearchScope.SUBTREE
        async with self._one_at_a_time:
            return await self._conn.search(
                base, scope, filter_exp=filter_exp, attrlist=attrlist, timeout=TIMEOUT_SECONDS
            )

    async def add(self, entry: LDAPEntry) -> Any:
        _refused_in_dev_mode("add", entry.dn)
        async with self._one_at_a_time:
            return await self._conn.add(entry, timeout=TIMEOUT_SECONDS)

    async def modify(self, entry: LDAPEntry) -> Any:
        _refused_in_dev_mode("modify", entry.dn)
        async with self._one_at_a_time:
            return await entry.modify(timeout=TIMEOUT_SECONDS)


def _unbound(entry: LDAPEntry) -> LDAPEntry:
    """`entry`, with its dn and values, bound to no connection: one a write asked of raises `ValueError`."""
    copy = LDAPEntry(entry.dn)
    for name, values in entry.items():
        if name.lower() != "dn":
            copy[name] = values
    return copy


def escaped(value: str) -> str:
    """A value as a search filter may hold it: `*`, `(` and `)` matched as themselves."""
    return bonsai.escape_filter_exp(value)


def uid_of(dn: str) -> str:
    """The uid a person's dn names."""
    return dn.split(",")[0].split("=")[-1]


def _person_dn(uid: str) -> str:
    """The dn under which a group entry names one of the people it holds."""
    return f"uid={uid},ou=people,dc=apache,dc=org"


class Base(abc.ABC, pydantic.BaseModel):
    ldap_entry: LDAPEntry

    model_config = pydantic.ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    @abc.abstractmethod
    def base(cls) -> str: ...

    @classmethod
    @abc.abstractmethod
    def attributes(cls) -> list[str]: ...

    async def modify(self, conn: Connection) -> None:
        await conn.modify(self.ldap_entry)

    @classmethod
    async def find_one(cls: type[B], filter: str, conn: Connection) -> B | None:
        result = await conn.search(cls.base(), filter, cls.attributes())

        if len(result) == 1:
            return cls(ldap_entry=result[0])
        else:
            return None

    @classmethod
    async def find_many(cls: type[B], filter: str | None, conn: Connection) -> list[B]:
        result = await conn.search(cls.base(), filter, cls.attributes())

        return [cls(ldap_entry=e) for e in result]

    def _get_value(self, name: str) -> str | None:
        ldap_value = self.ldap_entry.get(name)
        if ldap_value is not None and len(ldap_value) > 0:
            return str(ldap_value[0])
        else:
            return None


_GENERALIZED_TIME: Final = re.compile(
    r"(?P<at>\d{14})(?:[.,]\d+)?(?:[Zz]|(?P<sign>[+-])(?P<hours>\d{2})(?P<minutes>\d{2})?)"
)
"""LDAP's generalized time (RFC 4517 3.3.13) as a server writes `createTimestamp`: `20160720223917Z`, a fraction
of the second after `.` or `,`, and `Z` or an offset in hours, with or without minutes. Minutes and seconds are
required: the RFC lets them go, a server does not, and a time without them is refused rather than guessed at."""


class People(Base):
    @classmethod
    def base(cls) -> str:
        return "ou=people,dc=apache,dc=org"

    @classmethod
    def attributes(cls) -> list[str]:
        # `createTimestamp` is operational: a server answers it only to a search that names it
        return ["cn", "uid", "mail", "createTimestamp"]

    def person(self) -> Person | None:
        """The account as the directory knows it: its uid, the public name LDAP has (`cn`), and its
        addresses, the apache.org one first and then `mail` where it is another. None without a uid."""
        # here, not at the top: `app.directory.people` reads LDAP through this module
        from app.directory.people import Person

        uid = self._get_value("uid")
        name = self._get_value("cn")
        email = self._get_value("mail")

        if uid is None:
            # not the name, which this repository's logs never hold (AGENTS.md)
            _LOGGER.warning("an LDAP account with no uid is left out")
            return None

        apache = f"{uid}@apache.org"
        return Person(uid=uid, name=name, mail=(apache,) if email in (None, apache) else (apache, email))

    def created(self) -> str | None:
        """When LDAP created the account (`createTimestamp`), as LDAP writes it; None where the entry does not say."""
        return self._get_value("createTimestamp")


def day_of(stamp: str, uid: str) -> datetime.date | None:
    """The day `stamp`, in LDAP's generalized time, falls on in UTC whatever the machine's zone; None for a stamp that
    is not one, which is logged with the `uid` of the account it is for."""
    found = _GENERALIZED_TIME.fullmatch(stamp.strip())
    try:
        if found is None:
            raise ValueError(stamp)
        offset = datetime.timedelta(hours=int(found["hours"] or 0), minutes=int(found["minutes"] or 0))
        zone = datetime.timezone(-offset if found["sign"] == "-" else offset)
        at = datetime.datetime.strptime(found["at"], "%Y%m%d%H%M%S").replace(tzinfo=zone)
    except ValueError:
        _LOGGER.warning("unreadable createTimestamp '%s' for LDAP user '%s'", stamp, uid)
        return None
    return at.astimezone(datetime.UTC).date()


class PeopleGroup(Base):
    """An LDAP group entry that holds people, each named by their dn.

    A group keeps them under one or more attributes - `member` for everyone in it, and
    `owner` where the group distinguishes those who run it - and the accessors below read
    and write any of them the same way."""

    def _people(self, attribute: str) -> list[str]:
        return self.ldap_entry[attribute]

    def _people_uids(self, attribute: str) -> list[str]:
        return [uid_of(dn) for dn in self._people(attribute)]

    def _add_person(self, attribute: str, uid: str) -> None:
        self.ldap_entry.change_attribute(attribute, LDAPModOp.ADD, _person_dn(uid))

    def _remove_person(self, attribute: str, uid: str) -> None:
        self.ldap_entry.change_attribute(attribute, LDAPModOp.DELETE, _person_dn(uid))

    def _set_people(self, attribute: str, uids: list[str]) -> None:
        self.ldap_entry.change_attribute(attribute, LDAPModOp.REPLACE, *[_person_dn(uid) for uid in uids])

    @property
    def member(self) -> list[str]:
        return self._people("member")

    @property
    def member_uids(self) -> list[str]:
        return self._people_uids("member")

    def add_member(self, uid: str) -> None:
        self._add_person("member", uid)

    def remove_member(self, uid: str) -> None:
        self._remove_person("member", uid)

    def set_members(self, uids: list[str]) -> None:
        self._set_people("member", uids)


class Project(PeopleGroup):
    @classmethod
    def base(cls) -> str:
        return "ou=project,ou=groups,dc=apache,dc=org"

    @classmethod
    def attributes(cls) -> list[str]:
        return ["member", "owner", "dn"]

    @property
    def owner(self) -> list[str]:
        return self._people("owner")

    @property
    def owner_uids(self) -> list[str]:
        return self._people_uids("owner")

    def set_owners(self, uids: list[str]) -> None:
        self._set_people("owner", uids)

    def add_owner(self, uid: str) -> None:
        self._add_person("owner", uid)

    def remove_owner(self, uid: str) -> None:
        self._remove_person("owner", uid)

    @classmethod
    async def add(cls, cn: str, owner_uids: list[str], conn: Connection) -> None:
        entry = LDAPEntry(dn=f"cn={cn},{cls.base()}")
        entry["objectClass"] = ["top", "groupOfNames"]

        owners = [_person_dn(uid) for uid in owner_uids]
        entry["member"] = owners
        entry["owner"] = owners

        await conn.add(entry)


class Service(PeopleGroup):
    @classmethod
    def base(cls) -> str:
        return "ou=groups,ou=services,dc=apache,dc=org"

    @classmethod
    def attributes(cls) -> list[str]:
        return ["member", "dn"]


async def retrieve_all_people() -> Sequence[tuple[Person, str | None]]:
    """Every account in LDAP that has a uid, each with when LDAP created it (`People.created`)."""

    async with connect() as conn:
        entries = await People.find_many("uid=*", conn)

    return [(person, entry.created()) for entry in entries if (person := entry.person()) is not None]


@contextlib.asynccontextmanager
async def connect() -> AsyncIterator[Connection]:
    ldap = optional.unwrap(config.get().ldap)
    client = bonsai.LDAPClient(ldap.uri)
    client.set_credentials("SIMPLE", ldap.binddn, ldap.bindpw)
    client.set_cert_policy("allow")
    client.set_async_connection_class(_ReadableConnection)

    conn = cast("_ReadableConnection", client.connect(is_async=True, timeout=TIMEOUT_SECONDS))
    try:
        await conn
        yield Connection(conn)
    finally:
        conn.close()
