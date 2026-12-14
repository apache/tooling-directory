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
import shutil

import quart.testing.app

from app import db, directory
from app.directory import roles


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
