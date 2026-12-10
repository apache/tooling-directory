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

"""The services the directory asks, served on loopback for a test: the roster's fake and BAT core's keys, and the
app's configuration pointing at them (`services`, which overrides the suite's own). A directory of tests takes
them by importing these into its conftest."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.fakes.roster import RosterFake
from tests.fakes.serving import BatCore

if TYPE_CHECKING:
    import pathlib
    from collections.abc import AsyncIterator


@pytest.fixture
async def roster_fake() -> AsyncIterator[RosterFake]:
    """The roster on loopback, where the app asks it (`roster.url`): knowing nothing - no change, no podling, no
    body, and committee-info it cannot read - until a test changes it."""
    async with RosterFake() as fake:
        yield fake


@pytest.fixture
async def bat(tmp_path: pathlib.Path) -> AsyncIterator[BatCore]:
    """BAT core's keys on loopback, where the app reads them (`agenda.url`), and a JWT it signs for a test."""
    async with BatCore(tmp_path / "bat-keys") as core:
        yield core


@pytest.fixture
def services(roster_fake: RosterFake, bat: BatCore) -> dict[str, dict[str, str]]:
    """The app asking the roster's fake, and checking BAT core's JWTs against the keys `bat` publishes."""
    return {"agenda": {"url": bat.url}, "roster": {"url": roster_fake.url}}
