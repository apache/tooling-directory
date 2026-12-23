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

"""The directory service: what the roster says about the Foundation's people, carried into LDAP.

It reads two things of the roster, over HTTP (`app.roster.client`): its changes, and its record, which it squares
cn=pmc-chairs with. BAT reads what it keeps through its routes: its own place in the roster's changes
(`RosterCursor`), its audit log of LDAP (`audit`) and its daily comparison, which BAT's /admin/server-status asks
of `GET /api/directory/status`.

It is also who BAT asks who a uid is (`people`), and it reads LDAP again on each of LDAP's change events, logging
what somebody else changed (`on_ldap_event`, which `app.tasks` listens with). Once a day it compares the groups it
writes with the roster (`drift`). Its routes are in `app.directory.api`.

A notification only wakes it. What it does is catch up: every change after its place, in the order
the roster made them. A change that fails stops the catch-up and is tried again at the next, with every
later one waiting behind it - a member added and then removed must reach LDAP in that order. See
docs/directory.md.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Final

from asfauthz.quart.service_http import UnavailableError
from asfauthz.service_identity import DIRECTORY, acting_as

from app import config, read_only
from app.directory import audit, drift, service, write
from app.loop_lock import LoopLock
from app.roster import client as roster_client

if TYPE_CHECKING:
    from app.directory.tables import RosterCursor

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

CONSUMER: Final[str] = "directory"

_LOCK: Final = LoopLock()
"""One catch-up at a time: a notification arriving mid-way would otherwise apply the same change
twice, concurrently."""


NO_PLACE: Final = (
    "no place in the roster's changes: the database is not a copy of BAT's directory.db (apache/tooling-migration#8)"
)
"""Why a directory with LDAP and a new database applies nothing (`find_its_place`)."""

_UNPLACED: list[bool] = [False]


def idle() -> str | None:
    """Why this service applies nothing at all, or None where it catches up."""
    if _UNPLACED[0]:
        return NO_PLACE
    if not config.get().is_ldap_configured() and not config.get().base.dev_mode:
        return "no LDAP configured"
    return None


async def find_its_place() -> None:
    """At startup: a directory with LDAP and no place in the roster's changes started from a database of its own,
    and not from BAT's copy - it would carry every change the roster ever made into LDAP again, from the first. It
    applies nothing until its place is there (`idle`), restored from BAT's database or set by hand."""
    _UNPLACED[0] = config.get().is_ldap_configured() and not await service.has_roster_cursor(CONSUMER)
    if _UNPLACED[0]:
        _LOGGER.error("directory: %s", NO_PLACE)


@acting_as(DIRECTORY)
async def catch_up() -> str | None:
    """Carry every change the roster made since this service's place into LDAP, in order, read as the
    roster's API answers them (`app.roster.client.changes`), until a read comes back empty: a read shorter
    than the client asked for is not the end, since the server may cap a read lower. Answers what kept it from
    carrying out every change, for the listener that ran it (`app.pubsub`): None where nothing did."""
    if idle() is not None:
        # not a failure to record: nothing was tried, and the log keeps it for when there is one
        _LOGGER.warning("directory: no LDAP is configured, leaving the roster's changes unapplied")
        return f"it applies none of the roster's changes: {idle()}"

    if (reason := await read_only.refusal()) is not None:
        # its place stays where it is, and the next catch-up after the switch carries out what waited
        _LOGGER.info("directory: read-only, leaving the roster's changes for later (%s)", reason)
        return f"the directory is read-only: {reason}"
    async with _LOCK:
        cursor = await service.get_roster_cursor(CONSUMER)
        began, first = time.monotonic(), None
        while changes := await roster_client.changes(after=cursor.applied_through):
            for change in changes:
                if (stopped := await _step(change, cursor)) is not None:
                    return stopped
                first = change.id if first is None else first
        if first is None:
            _LOGGER.info("directory: no roster change after #%s", cursor.applied_through)
        else:
            _LOGGER.info(
                "directory: carried out roster changes #%s to #%s in %.2f s",
                first,
                cursor.applied_through,
                time.monotonic() - began,
            )
        return None


async def _step(change: roster_client.Change, cursor: RosterCursor) -> str | None:
    """Carry out one change and move the place past it; or, where the catch-up stops at it, what it answers."""
    _LOGGER.info("directory: roster change %s", _described(change))
    try:
        failure = await _carried_out(change)
    except read_only.ReadOnlyError as ex:
        _LOGGER.info("directory: read-only since this catch-up began, stopping before #%s", change.id)
        return f"the directory is read-only: {ex}"
    if failure is not None:
        cursor.stopped_at, cursor.detail = change.id, failure
        await service.save_roster_cursor(cursor)
        _LOGGER.warning("directory: stopped at roster change %s: %s", change.id, failure)
        return f"it stopped at roster change #{change.id}; the log says why"
    cursor.applied_through, cursor.stopped_at, cursor.detail = change.id, None, None
    await service.save_roster_cursor(cursor)
    return None


def _described(change: roster_client.Change) -> str:
    """One change for the log: its number, what changed, the body, and the uid it was for - never a name. In dev mode
    the directory writes nothing to LDAP (`_carried_out`), and the line says so."""
    line = f"#{change.id}: {change.change} {change.body_kind} {change.body_name}"
    if change.uid is not None:
        line += f" ({change.uid})"
    if config.get().base.dev_mode:
        line += ", not written to LDAP in dev mode"
    return line


@acting_as(DIRECTORY)
async def reread() -> None:
    """Read every account and every group the directory writes again, logging what changed unannounced:
    at startup, after a gap in LDAP's events, and once a day. Nothing to read without LDAP."""
    if not config.get().is_ldap_configured():
        return
    try:
        logged = await audit.reread()
    except UnavailableError as error:
        # the roster is not up, as it is not while it restarts: nothing is wrong that its next answer does not mend
        _LOGGER.warning(
            "directory: LDAP was not read again, the roster did not answer: %s. The audit has the last reading, and "
            "reads again after the next gap in LDAP's events or at 03:45, whichever comes first",
            error,
        )
        return
    except Exception:
        # the audit is a record of LDAP, not a condition of serving: the roster reads LDAP itself
        _LOGGER.exception("directory: could not read LDAP again")
        return
    if logged:
        _LOGGER.warning("directory: %d changes in LDAP since it was last read", logged)


@acting_as(DIRECTORY)
async def on_ldap_event(event: dict[str, Any]) -> None:
    """One of LDAP's change events, as pubsub hands it over (`app.tasks`): read the entry
    its `dn` names again and log what changed (`audit.observe`) - or, where that fails, everything again."""
    dn = event.get("dn")
    _LOGGER.info("directory: LDAP changed %s, reading it again", dn)
    try:
        await audit.observe(dn)
    except Exception:
        _LOGGER.exception("directory: could not read %s again", dn)
        # everything again, or the account the event named stays as it was until the next full reading: the next gap in
        # LDAP's events, or the daily check at 03:45 (`app.tasks`)
        await reread()


@acting_as(DIRECTORY)
async def check() -> None:
    """Once a day: read LDAP again, and compare the groups the directory writes with the roster."""
    if not config.get().is_ldap_configured():
        return
    await reread()
    try:
        await drift.compare()
    except UnavailableError as error:
        # the roster is not up, as it is not while it restarts: the status page says when the comparison failed, and
        # this line says why
        _LOGGER.warning(
            "directory: LDAP was not compared with the roster, the roster did not answer: %s. The status page says so, "
            "and the comparison runs again at 03:45",
            error,
        )


async def _carried_out(change: roster_client.Change) -> str | None:
    """Why this change could not be carried out, or None where it was - or deliberately was not."""
    if config.get().base.dev_mode:
        # there is no directory but the production one to write to, which `ldap.Connection` refuses in dev mode:
        # not tried, so that it is not taken for a failure every later change waits behind
        return None
    try:
        await write.carry_out(change)
    except read_only.ReadOnlyError:
        # not a failure of this change: the switch came on while the catch-up ran, and its place stays as it is
        raise
    except Exception as ex:
        _LOGGER.exception("directory: roster change %s was not carried out", change.id)
        return f"{type(ex).__name__}: {ex}"
    return None
