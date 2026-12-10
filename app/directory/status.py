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

"""What the directory says of itself on BAT's server status page, which BAT asks at `GET /api/directory/status`
(`app.directory.api.checks`): its place in the roster's changes, why it applies none where it has nowhere to
write, the newest changes somebody else made to a group it writes, and its last comparison with the roster."""

from __future__ import annotations

import dataclasses
from typing import Any, Final

from app import directory
from app.directory import drift, service

NEWEST_UNEXPECTED: Final[int] = 24
"""How many of the newest unsettled changes somebody else made are answered; the rest are in the audit log."""


_UNEXPECTED_FIELDS: Final = {"at", "entry", "attribute", "change", "value", "by"}
"""What BAT's client reads of an unsettled change (`Unexpected`, apache/tooling-agenda `app/directory/client.py`)."""


async def document() -> dict[str, Any]:
    """The answer of `GET /api/directory/status`, before it is written as JSON."""
    cursor = await service.get_roster_cursor(directory.CONSUMER)
    unexpected = await service.get_directory_audit(NEWEST_UNEXPECTED, unexpected=True)
    last = drift.last_drift()
    return {
        "cursor": cursor.model_dump(include={"applied_through", "stopped_at", "detail"}),
        "idle": directory.idle(),
        "unexpected": [row.model_dump(include=_UNEXPECTED_FIELDS) for row in unexpected],
        "drift": None if last is None else dataclasses.asdict(last),
    }
