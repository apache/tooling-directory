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

"""An LDAP server in memory, for the tests: what the directory reads its people, groups and roles from, and
writes the roster's changes into. BAT's behaviour record's (apache/tooling-agenda `tests/behaviour/directory.py`),
less how BAT seeds it from its own fixture.

It stands in at `ldap.connect`, the one door every reader and writer of LDAP goes through, and answers
the three things the directory asks of a connection - `search`, `add`, `modify` - over entries held as plain
dictionaries. Searches understand the filters it sends: equality, `*` wildcards, `&`, `|`, `!`. So the directory
reads and writes through its own code; only the server is not real. What is written is logged.

It answers as strictly as a server: a modify applies the operations bonsai queued on the entry, not
the values it ends up holding, and refuses - as `bonsai.TypeOrValueExists`, `NoSuchAttribute`,
`NoSuchObjectError`, `AlreadyExists` or `ObjectClassViolation` - a value added that is there, one deleted
that is not, an entry that is not there or already is, a group left with no member, and a search under no
entry. A refusal is logged too, and changes nothing.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fnmatch
import re
from typing import TYPE_CHECKING, Any

import bonsai

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

PEOPLE = "ou=people,dc=apache,dc=org"
SERVICES = "ou=groups,ou=services,dc=apache,dc=org"
PROJECTS = "ou=project,ou=groups,dc=apache,dc=org"
SEEDED_BY = "cn=fixture,dc=apache,dc=org"
REPLACED = 2
"""bonsai's status for an attribute set whole (`LDAPModOp.REPLACE`); 1 is values added or deleted."""
OPERATIONAL = frozenset({"createtimestamp"})
"""What a server keeps on an entry and answers only to a search that names it."""
CONTAINERS = frozenset(dn.lower() for dn in (PEOPLE, SERVICES, PROJECTS))
"""The entries a server holds above the people and the groups, which a search may start at however empty."""


def person_dn(uid: str) -> str:
    return f"uid={uid},{PEOPLE}"


# --- filters ------------------------------------------------------------------------------------


def _unescaped(value: str) -> str:
    return re.sub(r"\\([0-9a-fA-F]{2})", lambda match: chr(int(match.group(1), 16)), value)


def _parse(text: str, at: int = 0) -> tuple[Any, int]:
    """One filter from `text` at `at`, as nested tuples, and where it ended."""
    if text[at] != "(":
        return ("=", *text.split("=", 1)), len(text)
    at += 1
    if text[at] in "&|!":
        operator, at, terms = text[at], at + 1, []
        while text[at] == "(":
            term, at = _parse(text, at)
            terms.append(term)
        return (operator, terms), at + 1
    end = text.index(")", at)
    attribute, value = text[at:end].split("=", 1)
    return ("=", attribute, value), end + 1


def _matches(entry: dict[str, list[str]], condition: Any) -> bool:
    operator = condition[0]
    if operator == "&":
        return all(_matches(entry, term) for term in condition[1])
    if operator == "|":
        return any(_matches(entry, term) for term in condition[1])
    if operator == "!":
        return not _matches(entry, condition[1][0])
    _, attribute, value = condition
    values = [str(value).lower() for value in entry.get(attribute.lower(), [])]
    if value == "*":
        return bool(values)
    wanted = _unescaped(value).lower()
    if "*" in wanted:
        return any(fnmatch.fnmatchcase(found, wanted) for found in values)
    return wanted in values


# --- the server ---------------------------------------------------------------------------------


@dataclasses.dataclass
class Server:
    entries: dict[str, dict[str, list[str]]] = dataclasses.field(default_factory=dict)
    """By lower-cased dn; attribute names lower-cased, as LDAP compares them."""
    writes: list[str] = dataclasses.field(default_factory=list)
    """Every add and modify, in order, as a line each."""
    writer: str = "cn=bat,dc=apache,dc=org"
    searches: int = 0
    """How many searches the directory has made: an event it was told of and read nothing for reached nothing."""
    asked: list[tuple[str, str | None, list[str]]] = dataclasses.field(default_factory=list)
    """Each search, as its base, its filter and the attributes it asked for."""

    def put(self, dn: str, **attributes: list[str]) -> None:
        self.entries[dn.lower()] = {"dn": [dn], "modifiersname": [SEEDED_BY]} | {
            name.lower(): list(values) for name, values in attributes.items()
        }

    def written_by(self, by: str | None, dn: str, **attributes: list[str]) -> None:
        """`attributes` set on the entry at `dn` by somebody other than the directory - by nobody LDAP names, where
        `by` is None - as a write round the directory leaves it: an attribute given no value is gone, and a group left
        with no member is refused, as `modify` refuses it. Not logged: the directory did not write it."""
        stored = self.entries[dn.lower()]
        after = {name: list(values) for name, values in stored.items()}
        for name, values in attributes.items():
            if values:
                after[name.lower()] = list(values)
            else:
                after.pop(name.lower(), None)
        if "groupofnames" in {value.lower() for value in after.get("objectclass", [])} and not after.get("member"):
            raise bonsai.ObjectClassViolation(f"{dn}: a groupOfNames needs a member")
        stored.clear()
        stored.update(after, modifiersname=[] if by is None else [by])

    def _entry(self, stored: dict[str, list[str]], attributes: list[str]) -> bonsai.LDAPEntry:
        entry = bonsai.LDAPEntry(stored["dn"][0])
        wanted = {name.lower() for name in attributes}
        for name, values in stored.items():
            if name != "dn" and (name in wanted or (not wanted and name not in OPERATIONAL) or name == "cn"):
                entry[name] = values
                # as a search answers it: nothing queued to change, so that a modify sends only what the directory
                # changed after reading it
                listed = entry[name]
                listed.added.clear()
                listed.deleted.clear()
                listed.status = 0
        return entry

    def search(
        self, base: str, filter_exp: str | None, attributes: list[str], *, one_level: bool = False
    ) -> list[bonsai.LDAPEntry]:
        self.searches += 1
        self.asked.append((base, filter_exp, list(attributes)))
        condition = _parse(filter_exp or "(objectClass=*)")[0]
        base = base.lower()
        if base not in CONTAINERS and not any(dn == base or dn.endswith("," + base) for dn in self.entries):
            raise bonsai.NoSuchObjectError(base)
        found = [
            stored
            for dn, stored in sorted(self.entries.items())
            if (dn.partition(",")[2] == base if one_level else dn == base or dn.endswith("," + base))
            and (filter_exp is None or _matches(stored, condition))
        ]
        return [self._entry(stored, attributes) for stored in found]

    def _refuse(self, error: type[Exception], operation: str, dn: str, why: str) -> None:
        self.writes.append(f"refused {operation} {dn}: {error.__name__}: {why}")
        raise error(why)

    def add(self, entry: bonsai.LDAPEntry) -> None:
        dn = str(entry.dn)
        if dn.lower() in self.entries:
            self._refuse(bonsai.AlreadyExists, "add", dn, "the entry exists")
        attributes = {name.lower(): [str(value) for value in values] for name, values in entry.items() if name != "dn"}
        # the attribute the dn names, which a server keeps on the entry whether or not it was sent
        named, _, value = dn.split(",", 1)[0].partition("=")
        attributes.setdefault(named.lower(), [value])
        self.put(dn, **attributes)
        self.entries[dn.lower()]["modifiersname"] = [self.writer]
        self.writes.append(
            f"add {dn}: " + "; ".join(f"{name}={sorted(values)}" for name, values in sorted(attributes.items()))
        )

    def modify(self, entry: bonsai.LDAPEntry) -> None:
        """The operations bonsai queued on `entry`, applied as a server applies them: all or none, adding
        a value that is there or deleting one that is not refused, and a group left with no member refused
        - and the entry's final values, which bonsai does not send, ignored."""
        dn = str(entry.dn)
        if dn.lower() not in self.entries:
            self._refuse(bonsai.NoSuchObjectError, "modify", dn, "no such entry")
        stored = self.entries[dn.lower()]
        after = {name: list(values) for name, values in stored.items()}
        changes = []
        status = entry._status()
        for name, queued in sorted(status.items()):
            if name.startswith("@") or name.lower() == "modifiersname" or not queued["@status"]:
                continue
            changes.append(self._applied(after, dn, name.lower(), queued, [str(value) for value in entry[name]]))
        for name in status["@deleted_keys"]:
            if name.lower() not in after:
                self._refuse(bonsai.NoSuchAttribute, "modify", dn, f"no {name} to delete")
            del after[name.lower()]
            changes.append(f"{name.lower()} deleted")
        classes = {value.lower() for value in after.get("objectclass", [])}
        if "groupofnames" in classes and not after.get("member"):
            self._refuse(bonsai.ObjectClassViolation, "modify", dn, "a groupOfNames needs a member")
        stored.clear()
        stored.update(after, modifiersname=[self.writer])
        self.writes.append(f"modify {dn}: " + ("; ".join(changes) or "nothing"))

    def _applied(self, after: dict[str, list[str]], dn: str, name: str, queued: Any, values: list[str]) -> str:
        """One attribute's queued change, applied to `after`, as the line the write log gets."""
        if queued["@status"] == REPLACED:
            after[name] = sorted(values)
            return f"{name} replaced by {sorted(values)}"
        held = after.get(name, [])
        lowered = [value.lower() for value in held]
        for value in map(str, queued["@deleted"]):
            if value.lower() not in lowered:
                self._refuse(bonsai.NoSuchAttribute, "modify", dn, f"{name} has no {value}")
            del held[lowered.index(value.lower())]
            lowered.remove(value.lower())
        for value in map(str, queued["@added"]):
            if value.lower() in lowered:
                self._refuse(bonsai.TypeOrValueExists, "modify", dn, f"{name} has {value} already")
            held.append(value)
            lowered.append(value.lower())
        after[name] = sorted(held)
        return f"{name} +{sorted(map(str, queued['@added']))} -{sorted(map(str, queued['@deleted']))}"


class _Connection:
    """What `ldap.connect` yields, answering as `ldap.Connection` does - a write refused in dev mode included."""

    def __init__(self, server: Server) -> None:
        self._server = server

    async def search(
        self, base: str, filter_exp: str | None, attrlist: list[str], *, one_level: bool = False
    ) -> list[bonsai.LDAPEntry]:
        return self._server.search(base, filter_exp, attrlist, one_level=one_level)

    async def add(self, entry: bonsai.LDAPEntry) -> None:
        _guarded("add", entry)
        self._server.add(entry)

    async def modify(self, entry: bonsai.LDAPEntry) -> None:
        _guarded("modify", entry)
        self._server.modify(entry)


def _guarded(operation: str, entry: bonsai.LDAPEntry) -> None:
    from app.directory import ldap

    ldap._refused_in_dev_mode(operation, entry.dn)


def connector(server: Server) -> Any:
    @contextlib.asynccontextmanager
    async def connect() -> AsyncIterator[_Connection]:
        yield _Connection(server)

    return connect


def stand_in(monkeypatch: Any, server: Server) -> Any:
    """Put `server` in at `ldap.connect`, and answer the module it was put into.

    The module is reached through `app.directory.people`, which binds the one the directory reads and writes LDAP
    with, and not by that module's own path: the path moves with the directory's code
    (apache/tooling-migration#5), and the binding does not. Patched on the module itself, so every name
    bound to it - in `audit`, `settle`, `write` and the rest - reaches the stand-in.
    """
    from app.directory import people

    monkeypatch.setattr(people.ldap, "connect", connector(server))
    return people.ldap
