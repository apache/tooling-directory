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

"""The services the directory asks, on loopback for every test here (`tests.fakes.fixtures`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app import aliases
from tests.fakes import aliases as fixture
from tests.fakes.fixtures import bat, roster_fake, services

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["bat", "roster_fake", "services"]


@pytest.fixture(autouse=True)
def _alias_table() -> Iterator[None]:
    """The roster's table, as an app's start gives it, for a test that reads a name with no app; and again after
    each test, for the next one, whatever table the test left."""
    aliases.use(fixture.table())
    yield
    aliases.use(fixture.table())
