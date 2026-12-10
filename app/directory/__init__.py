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

It runs inside BAT for now and is written to be moved out. It knows two things about BAT, and each is
the call a service outside it would make instead: the roster's changes, and the roster's record, which
it squares cn=pmc-chairs with - both through the roster's client (`app.roster.client`: `changes` and
`record`). BAT reads what it writes only through its client: its own place in the roster's changes
(`RosterCursor`), its audit log of LDAP (`audit`) and its daily comparison, which /admin/server-status
asks of `client.status`.

It is also who BAT asks who a uid is (`people`), and it reads LDAP again on each of LDAP's change
events, logging what somebody else changed (`on_ldap_event`, which `app.webapp` registers with
`app.watched_changes.on_ldap`). Once a day it compares the groups it writes with the roster (`drift`).
Its routes are in `app.directory.api`, and its tables in the admin data browser in `app.directory.admin`.

A notification only wakes it. What it does is catch up: every change after its place, in the order
the roster made them. A change that fails stops the catch-up and is tried again at the next, with every
later one waiting behind it - a member added and then removed must reach LDAP in that order. See
docs/directory-service.md.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from asfauthz.service_identity import DIRECTORY, acting_as

from app import config
from app.directory import audit, drift, service, write
from app.loop_lock import LoopLock
from app.roster import client as roster_client

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

CONSUMER: Final[str] = "directory"

_LOCK: Final = LoopLock()
"""One catch-up at a time: a notification arriving mid-way would otherwise apply the same change
twice, concurrently."""


def idle() -> str | None:
    """Why this service applies nothing at all, or None where it catches up."""
    if not config.get().is_ldap_configured() and not config.get().base.dev_mode:
        return "no LDAP configured"
    return None


@acting_as(DIRECTORY)
async def catch_up() -> None:
    """Carry every change the roster made since this service's place into LDAP, in order, read as the
    roster's API answers them (`app.roster.client.changes`), until a read comes back empty: a read shorter
    than the client asked for is not the end, since the server may cap a read lower."""
    if idle() is not None:
        # not a failure to record: nothing was tried, and the log keeps it for when there is one
        _LOGGER.warning("directory: no LDAP is configured, leaving the roster's changes unapplied")
        return

    async with _LOCK:
        cursor = await service.get_roster_cursor(CONSUMER)
        while changes := await roster_client.changes(after=cursor.applied_through):
            for change in changes:
                failure = await _carried_out(change)
                if failure is not None:
                    cursor.stopped_at, cursor.detail = change.id, failure
                    await service.save_roster_cursor(cursor)
                    _LOGGER.warning("directory: stopped at roster change %s: %s", change.id, failure)
                    return
                cursor.applied_through, cursor.stopped_at, cursor.detail = change.id, None, None
                await service.save_roster_cursor(cursor)


@acting_as(DIRECTORY)
async def reread() -> None:
    """Read every account and every group the directory writes again, logging what changed unannounced:
    at startup, after a gap in LDAP's events, and once a day. Nothing to read without LDAP."""
    if not config.get().is_ldap_configured():
        return
    try:
        logged = await audit.reread()
    except Exception:
        # the audit is a record of LDAP, not a condition of serving: the roster reads LDAP itself
        _LOGGER.exception("directory: could not read LDAP again")
        return
    if logged:
        _LOGGER.warning("directory: %d changes in LDAP since it was last read", logged)


@acting_as(DIRECTORY)
async def on_ldap_event(event: dict[str, Any]) -> None:
    """One of LDAP's change events, as pubsub hands it over (`app.watched_changes.on_ldap`): read the entry
    its `dn` names again and log what changed (`audit.observe`) - or, where that fails, everything again."""
    dn = event.get("dn")
    try:
        await audit.observe(dn)
    except Exception:
        _LOGGER.exception("directory: could not read %s again", dn)
        # everything again, or the account the event named stays as it was until the 02:00 reading
        # (`data_bundle.reload_roster`)
        await reread()


@acting_as(DIRECTORY)
async def check() -> None:
    """Once a day: read LDAP again, and compare the groups the directory writes with the roster."""
    if not config.get().is_ldap_configured():
        return
    await reread()
    await drift.compare()


async def _carried_out(change: roster_client.Change) -> str | None:
    """Why this change could not be carried out, or None where it was - or deliberately was not."""
    if config.get().base.dev_mode:
        # there is no directory but the production one to write to
        return None
    try:
        await write.carry_out(change)
    except Exception as ex:
        _LOGGER.exception("directory: roster change %s was not carried out", change.id)
        return f"{type(ex).__name__}: {ex}"
    return None
