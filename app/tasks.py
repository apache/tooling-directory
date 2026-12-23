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

"""What the directory does besides answering a request: the hourly catch-up on the roster's changes, the daily
check and the public files every quarter of an hour, the two pubsub topics it hears - the roster's changes and LDAP's
- and its first reading of LDAP, of the roles and for the public files once it serves (`setup`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Final, cast

import quart_tasks
from asfauthz.quart import optional
from asfauthz.quart.service_http import RefusedError, UnavailableError

from app import alias_table, directory, pubsub, read_only
from app.directory import audit, comparison, people, public, roles

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from asfquart.base import QuartApp

    from app.config import AppConfig

_LOGGER: Final = logging.getLogger(__name__)

TASKS: Final = quart_tasks.QuartTasks()


@TASKS.cron("30 * * * *")
async def catch_up_and_read_the_roles_again() -> None:
    """Every hour: catch up on the roster's changes, for the notification that never arrived. And read the admins
    and the Secretaries again, whatever the catch-up met."""
    try:
        await _catch_up()
    finally:
        await roles.refresh()


@TASKS.cron("20 * * * *")
async def read_the_alias_table_again() -> None:
    """Every hour: the roster's alias table, which changes when the roster is deployed with another."""
    await alias_table.read_again()


async def _catch_up() -> None:
    """Catch up on the roster's changes, and log rather than raise where the roster refused or did not answer."""
    try:
        await directory.catch_up()
    except (RefusedError, UnavailableError) as ex:
        level = logging.ERROR if isinstance(ex, RefusedError) else logging.WARNING
        _LOGGER.log(level, "the directory could not catch up on the roster's changes: %s: %s", type(ex).__name__, ex)


def _then[**P, R](
    heard: Callable[P, Awaitable[R]], read_again: Callable[[], Awaitable[None]]
) -> Callable[P, Awaitable[R]]:
    """`heard`, and then the roles it may have changed read again (`read_again`), whatever it met - but where it was
    cancelled: the app is stopping, and reads the roles when it starts again, so a call to the roster then would only
    hold up the stop."""

    async def and_the_roles(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            answer = await heard(*args, **kwargs)
        except asyncio.CancelledError:
            raise
        except BaseException:
            await read_again()
            raise
        await read_again()
        return answer

    return and_the_roles


@TASKS.cron("*/15 * * * *")
@read_only.held
async def build_the_public_files() -> None:
    """Every quarter of an hour: build the public files again (`public.build`), as Whimsy's crons do, and compare them
    with Whimsy's (`comparison.compare`)."""
    await public.build()
    await comparison.compare()


@TASKS.cron("45 3 * * *")
async def check_the_directory_against_the_roster() -> None:
    """Once a day: read LDAP again and compare it with the roster."""
    await directory.check()


async def after_the_first_reading() -> None:
    """Once the first reading has compared LDAP with the last run's: what the roster changed while the directory was
    stopped is carried out, rather than at its next change or on the half hour - its writes logged as the directory's
    own, and what LDAP changed in the meantime already logged as somebody else's, by the reading. The roles were read
    beside the first reading. Then the public files are built, after the reading rather than beside it, which reads
    LDAP already."""
    try:
        await _catch_up()
    finally:
        await build_the_public_files()


def _listeners(app_config: AppConfig) -> list[pubsub.PubSubListener]:
    """The roster's topic, for its changes - the log moved, and the directory reads it after its place - and LDAP's,
    for an entry changed round the directory; none without pubsub. A change to the roster may be a new Secretary,
    and one to LDAP may be to `cn=tooling` or `cn=infrastructure-root`."""
    if not app_config.is_pubsub_configured():
        return []
    server = optional.unwrap(app_config.pubsub)
    return [
        pubsub.PubSubListener(
            directory.CONSUMER, server, "roster", None, _then(directory.catch_up, roles.refresh_secretaries)
        ),
        pubsub.PubSubListener(
            "directory: LDAP",
            server,
            "ldap",
            _then(directory.on_ldap_event, roles.refresh_admins),
            _then(directory.reread, roles.refresh_admins),
        ),
    ]


def _until_shutdown(quart_app: QuartApp, work: Callable[[], Awaitable[None]]) -> Callable[[], Awaitable[None]]:
    """`work`, a task that runs until it is stopped, stopped once the app begins to shut down: cancelled and waited for
    while Quart waits for its background tasks, and so before the database closes (`after_serving`). An error that ends
    `work` first is raised, for Quart to log as it logs any background task's."""

    async def until_shutdown() -> None:
        working = asyncio.ensure_future(work())
        # Quart types it by a protocol of `set` and `is_set`; what it makes is its `event_class`, `asyncio.Event`
        shutdown = cast("asyncio.Event", quart_app.shutdown_event)
        stopping = asyncio.ensure_future(shutdown.wait())
        try:
            await asyncio.wait({working, stopping}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()
            if not working.done():
                working.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await working
        if not working.cancelled():
            working.result()

    return until_shutdown


def setup(quart_app: QuartApp, app_config: AppConfig, test_environment: bool) -> None:
    """The tasks, unless under test, which runs each itself; and once the app serves, the first reading and the
    listeners."""
    if not test_environment:
        TASKS.init_app(quart_app)

    async def read() -> None:
        await asyncio.gather(directory.reread(), roles.refresh())
        # under test, as every task, when the test runs it
        if not test_environment:
            await after_the_first_reading()

    @quart_app.before_serving
    async def read_and_listen() -> None:
        # Before anything reads a name: the roster's route is anybody's, so it is asked with no credential, and
        # answers before the directory serves its keys. With neither the roster's table nor one kept, startup stops.
        await alias_table.read()
        # its own database alone, which the app has opened by now: before anything could catch up, or read LDAP
        await directory.find_its_place()
        await people.read_corrections()
        await audit.load()
        public.load()
        # Read once the app serves, and not before: the roster and BAT core check the JWT of a request the directory
        # makes against the keys it serves, which it cannot serve while this hook holds the startup. Until LDAP is
        # read its routes answer 503 (`people.NotReadError`), and until the roles are, a check refuses.
        # A background task of Quart's, not a runner of asfquart's: at shutdown Quart waits for it, and cancels it and
        # waits again, before the database closes (`after_serving`). A runner is cancelled after that, and not waited
        # for: a reading cut off mid-write left its connection to a disposed engine, whose close then waited forever.
        quart_app.add_background_task(read)
        # The listeners too, until the app begins to shut down: one writing the roster's cursor when the database closed
        # would leave its connection to a disposed engine, as the first reading did.
        for listener in _listeners(app_config):
            quart_app.add_background_task(_until_shutdown(quart_app, listener.start))
