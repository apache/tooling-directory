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

"""What the directory starts once it serves (`app.tasks.setup`), and how it stops it."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import shutil
import time
from typing import TYPE_CHECKING

import pytest
import quart.signals
import quart.testing.app

from app import db, directory, tasks
from app.directory import roles

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


async def test_the_first_reading_is_stopped_before_the_database_closes(app, monkeypatch, _migrated_db_template) -> None:
    """A reading still under way when the app stops is cancelled while the database is open, and waited for: one cut
    off after the database closed left a connection whose close never finished, and the test's loop with it."""
    started = asyncio.Event()
    database_open_when_stopped: list[bool] = []

    async def outlasts_the_app() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # a reading's own unwinding takes a step or two - a session rolled back and closed - and it is the end of
            # that the database has to outlast, not the cancel
            await asyncio.sleep(0.05)
            database_open_when_stopped.append(db.is_ready())
            raise

    async def nothing() -> None:
        return None

    monkeypatch.setattr(directory, "reread", outlasts_the_app)
    monkeypatch.setattr(roles, "refresh", nothing)
    shutil.copyfile(_migrated_db_template, db.db_path())
    # what Quart waits for a background task before it cancels it, which the stand-in would outlast
    app.config["BACKGROUND_TASK_SHUTDOWN_TIMEOUT"] = 0.1

    running = quart.testing.app.TestApp(app, startup_timeout=60, shutdown_timeout=60)
    await running.__aenter__()
    try:
        await asyncio.wait_for(started.wait(), 10)
    finally:
        await running.__aexit__(None, None, None)

    # stopped, and stopped while the database was still there to finish a write on
    assert database_open_when_stopped == [True]


@dataclasses.dataclass
class _Listener:
    """What the app starts for a pubsub listener (`app.tasks._listeners`): a name and a `start` that runs until it is
    stopped."""

    name: str
    start: Callable[[], Awaitable[None]]


async def _nothing() -> None:
    return None


async def _serve_until(app, monkeypatch, _migrated_db_template, listener: _Listener, ready: asyncio.Event) -> float:
    """The app served with `listener` as its one pubsub listener, until `ready`; how long its shutdown took."""
    monkeypatch.setattr(directory, "reread", _nothing)
    monkeypatch.setattr(roles, "refresh", _nothing)
    monkeypatch.setattr(tasks, "_listeners", lambda _config: [listener])
    shutil.copyfile(_migrated_db_template, db.db_path())

    running = quart.testing.app.TestApp(app, startup_timeout=60, shutdown_timeout=60)
    await running.__aenter__()
    try:
        await asyncio.wait_for(ready.wait(), 10)
    finally:
        began = time.monotonic()
        await running.__aexit__(None, None, None)
    return time.monotonic() - began


async def test_a_listener_is_stopped_before_the_database_closes(app, monkeypatch, _migrated_db_template) -> None:
    """A listener runs until the app stops: it is cancelled while the database is open, and waited for, and at once -
    not after the time Quart gives a background task that does not end by itself."""
    started = asyncio.Event()
    database_open_when_stopped: list[bool] = []

    async def listens() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # a catch-up writing the roster's cursor takes a step or two to unwind, and the database has to outlast it
            await asyncio.sleep(0.05)
            database_open_when_stopped.append(db.is_ready())
            raise

    took = await _serve_until(app, monkeypatch, _migrated_db_template, _Listener("test", listens), started)

    assert database_open_when_stopped == [True]
    assert took < app.config["BACKGROUND_TASK_SHUTDOWN_TIMEOUT"]


async def test_a_listener_that_fails_is_logged_when_it_fails(app, monkeypatch, _migrated_db_template, caplog) -> None:
    """Logged as it fails, while the app goes on serving - not held until the app stops, which may be weeks later."""
    logged = asyncio.Event()

    async def fails() -> None:
        raise RuntimeError("the listener escaped its loop")

    def heard(_sender: object, **_kwargs: object) -> None:
        logged.set()

    # the app is still serving when Quart reports it: _serve_until stops the app only once it has
    with caplog.at_level(logging.ERROR), quart.signals.got_background_exception.connected_to(heard):
        await _serve_until(app, monkeypatch, _migrated_db_template, _Listener("test", fails), logged)

    # by the app, as Quart logs a background task's error - not only by asyncio, when the task is collected
    reported = [record for record in caplog.records if record.name == app.logger.name and record.exc_info]
    assert [str(record.exc_info[1]) for record in reported] == ["the listener escaped its loop"]


async def test_a_listener_cancelled_mid_change_does_not_read_the_roles_again() -> None:
    """Stopping: the roles are read when the app starts again, and a call to the roster would only hold up the stop."""
    read: list[str] = []
    started = asyncio.Event()

    async def heard() -> None:
        started.set()
        await asyncio.Event().wait()

    async def read_again() -> None:
        read.append("roles")

    task = asyncio.ensure_future(tasks._then(heard, read_again)())
    await started.wait()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert read == []


async def test_a_change_that_fails_still_reads_the_roles_again() -> None:
    read: list[str] = []

    async def heard() -> None:
        raise RuntimeError("the roster cannot answer")

    async def read_again() -> None:
        read.append("roles")

    with pytest.raises(RuntimeError):
        await tasks._then(heard, read_again)()
    await tasks._then(_nothing, read_again)()

    assert read == ["roles", "roles"]
