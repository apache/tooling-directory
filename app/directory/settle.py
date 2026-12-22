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

"""Settling a change somebody made round the roster to a group the directory writes - what the audit
log calls unexpected (`app.directory.audit`). The Secretary settles each one of two ways:

- **undone**: the directory puts the group back, adding who was taken off or taking off who was added,
  and logs that write as its own;
- **kept**: the change stands - the files are being put right by hand, say - and LDAP is not touched.

Either way the row says how, by whom and when, and leaves the list of what is still to settle. A
chair or a director is not carried into the roster from here: the board decides both.

An undo that would move a group away from what the roster holds is refused: the roster's next write
would take it back, and whoever made the change may have been right - Whimsy adding a newly appointed
chair before BAT did, say. That change is kept, and the record put right if it is wrong.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
from typing import TYPE_CHECKING, Final

from app import read_only
from app.directory import audit, dns, ldap, service
from app.loop_lock import LoopLock
from app.roster import client as roster_client
from app.roster.client import VACANT, Kind

if TYPE_CHECKING:
    from collections.abc import Iterable

    from app.directory.tables import DirectoryAudit
    from app.roster.client import Body

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

UNDONE: Final[str] = "undone"
KEPT: Final[str] = "kept"

# SQLite's INTEGER: an id past it is no row, not an error from the store
_LARGEST_ID: Final[int] = 2**63 - 1

# one settlement at a time, so two cannot both read a row as unsettled and both act on it
_SETTLING: Final = LoopLock()


class NotFoundError(LookupError):
    """No such row in the audit log, or no such group in LDAP."""


class NotSettleableError(ValueError):
    """The row is no change made round the roster, or one already settled, or one this cannot put back."""


class LdapWriteError(RuntimeError):
    """LDAP could not be read or written: nothing was changed, and the row is left unsettled."""


class NotRecordedError(RuntimeError):
    """LDAP was put back, and the row could not be marked so."""


class RosterUnavailableError(RuntimeError):
    """The roster cannot be asked what it holds, so nothing was put back: its own error, raised only where the
    roster is asked (`_record`), so that LDAP or anything else that does not answer is not said to be the
    roster. A refusal is not one: trying again would not help."""


async def _record() -> list[Body]:
    try:
        return await roster_client.record()
    except roster_client.UnavailableError as ex:
        raise RosterUnavailableError(str(ex)) from ex


async def _unsettled(row_id: int) -> DirectoryAudit:
    row = await service.get_directory_audit_row(row_id) if 0 < row_id <= _LARGEST_ID else None
    if row is None:
        raise NotFoundError(f"the audit log has no row {row_id}")
    if not row.unexpected:
        raise NotSettleableError("only a change made round the roster is settled")
    if row.settled_how is not None:
        raise NotSettleableError(f"already {row.settled_how} by {row.settled_by}")
    return row


async def _settled(row: DirectoryAudit, how: str, by: str) -> DirectoryAudit:
    row.settled_how, row.settled_by, row.settled_at = how, by, datetime.datetime.now(datetime.UTC)
    if not await service.save_directory_audit_settlement(row):
        raise NotSettleableError("already settled")
    return row


async def keep(row_id: int, by: str) -> DirectoryAudit:
    """Let the change stand, and say who did."""
    async with _SETTLING:
        return await _settled(await _unsettled(row_id), KEPT, by)


def _group_of(dn: str) -> tuple[str, type[ldap.PeopleGroup]]:
    match = audit._RDN.match(dn.replace(" ", "").lower())
    if match is None or match["attr"] != "cn":
        raise NotSettleableError(f"{dn} is not a group")
    if match["parent"] == audit.SERVICES:
        return match["value"], ldap.Service
    if match["parent"] == dns.PROJECTS:
        return match["value"], ldap.Project
    raise NotSettleableError(f"{dn} is not a group the directory writes")


@dataclasses.dataclass(frozen=True)
class _Held:
    """Who the roster has one attribute of a group hold: `required` it keeps there, and - where the roster
    says who alone - `allowed`; None where somebody it does not know of may be there too."""

    required: frozenset[str] = frozenset()
    allowed: frozenset[str] | None = None


def _held(dn: str, attribute: str, bodies: Iterable[Body]) -> _Held:
    """What the roster says the group holds, by the rules the daily comparison reads it with
    (`app.directory.drift.differences`)."""
    current = [body for body in bodies if body.current]
    pmcs = [body for body in current if body.kind == Kind.PMC]
    if dn == audit.dn_of_service("pmc-chairs"):
        return _alone(body.chair for body in pmcs if body.chair is not None and body.chair != VACANT)
    if dn == audit.dn_of_service("board"):
        board = next((body for body in current if body.kind == Kind.BOARD), None)
        # with no board, the daily comparison says nothing of cn=board, and nor does this
        return _alone(board.members()) if board is not None else _Held()
    return _project(dn, attribute, pmcs)


def _alone(uids: Iterable[str]) -> _Held:
    """A group the roster says who alone is in."""
    held = frozenset(uids)
    return _Held(held, held)


def _project(dn: str, attribute: str, pmcs: list[Body]) -> _Held:
    body = next((body for body in pmcs if dn in dns.project_dns(body)), None)
    if body is None:
        return _Held()
    pmc = frozenset(body.members())
    if attribute == "owner":
        return _Held(pmc, pmc)
    return _Held(pmc | {m.uid for m in body.committers or [] if m.current})


def _refused_by_the_roster(row: DirectoryAudit, held: _Held) -> str | None:
    uid = row.value or ""
    if row.change == "added" and uid in held.required:
        return f"the roster has {uid} there, so its next write would put them back: keep the change"
    if row.change == "removed" and held.allowed is not None and uid not in held.allowed:
        return f"the roster does not have {uid} there, so its next write would take them off: keep the change"
    return None


def _uids(group: ldap.PeopleGroup, attribute: str) -> list[str]:
    """A group's uids for one attribute; bonsai raises `KeyError` for an attribute the entry lacks."""
    try:
        return list(group.member_uids if attribute == "member" else getattr(group, "owner_uids", []))
    except KeyError:
        return []


def _put_back(group: ldap.PeopleGroup, row: DirectoryAudit) -> None:
    """The opposite of the row's change, where the group does not already say it."""
    uid, adding = row.value or "", row.change == "removed"
    if row.attribute == "member":
        add, remove = group.add_member, group.remove_member
    elif row.attribute == "owner" and isinstance(group, ldap.Project):
        add, remove = group.add_owner, group.remove_owner
    else:
        raise NotSettleableError(f"a group's {row.attribute} is not put back")
    there = uid in _uids(group, row.attribute)
    if adding and not there:
        add(uid)
    elif not adding and there:
        remove(uid)


async def _write(row: DirectoryAudit, cn: str, kind: type[ldap.PeopleGroup]) -> bool:
    """The group put back, read and written under the audit's lock, so that no change seen in between is
    taken for the directory's own. False where LDAP already had it so, and nothing was written."""
    # the backstop under the gate, as for `write.carry_out`: a request the switch caught while it waited
    await read_only.refuse_to_write()
    async with ldap.connect() as conn, audit.LOCK:
        group = await kind.find_one(f"cn={ldap.escaped(cn)}", conn)
        if group is None:
            raise NotFoundError(f"LDAP has no group {row.entry}")
        before = audit.Group.of(group)
        _put_back(group, row)
        after = audit.Group.of(group)
        if after == before:
            return False
        await group.modify(conn)
        # read back, as the roster's own writes are (`write._modify`): a change made between the reading and
        # the write is somebody else's, though its event names the directory as the last to modify
        try:
            found = await kind.find_one(f"cn={ldap.escaped(cn)}", conn)
        except Exception:
            _LOGGER.exception("directory: could not read %s back after putting it back", row.entry)
            found = None
        await audit.wrote(row.entry, before, after, None, audit.Group.of(found) if found else None)
        return True


async def undo(row_id: int, by: str) -> DirectoryAudit:
    """Put the group back as it was before the change, log the write as the directory's own, and say who
    asked. Raises `NotFoundError` for a row or a group there is not, `NotSettleableError` for a row this
    will not put back, `RosterUnavailableError` where the roster cannot be asked what it holds and
    `LdapWriteError` where LDAP fails - the row is then left unsettled, and LDAP untouched - and
    `NotRecordedError` where LDAP was put back and the row could not be marked so."""
    async with _SETTLING:
        row = await _unsettled(row_id)
        if row.value is None:
            raise NotSettleableError("the change names nobody to put back")
        cn, kind = _group_of(row.entry)
        if (later := await service.get_later_directory_audit_row(row)) is not None:
            raise NotSettleableError(
                f"{row.value} was {later.change} there again later, and putting this change back would undo"
                " that one: settle the later change"
            )
        if refused := _refused_by_the_roster(row, _held(row.entry, row.attribute, await _record())):
            raise NotSettleableError(refused)
        try:
            written = await _write(row, cn, kind)
        except NotFoundError, NotSettleableError:
            raise
        except ldap.NotWrittenError as ex:
            # dev mode: not a failure to try again later, but a write this instance never makes
            raise NotSettleableError(str(ex)) from ex
        except Exception as ex:
            raise LdapWriteError(str(ex)) from ex
        done = f"took {row.value} off" if row.change == "added" else f"put {row.value} back"
        already = "" if written else ", which LDAP already had so"
        _LOGGER.info("[LDAP] %s: %s as %s, for %s%s", row.entry, done, row.attribute, by, already)
        try:
            return await _settled(row, UNDONE, by)
        except Exception as ex:
            raise NotRecordedError(f"LDAP was put back, and the row could not be marked undone: {ex}") from ex
