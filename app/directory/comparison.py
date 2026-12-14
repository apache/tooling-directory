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

"""The directory's public files against Whimsy's copies, before httpd on whimsy.apache.org sends their URLs here
(apache/tooling-migration, phase 3): each file the directory serves (`app.directory.public`) is compared with the one
Whimsy serves at `/public/`, as parsed JSON, after each build.

A difference counts once it has lasted `LASTING`: Whimsy builds some files hourly and the directory every quarter of
an hour, so a change either made shows in one file before the other. What is kept is where the two differ - a path
such as `people/<uid>/name` - and since when, never what either holds: a value can be a person's name, which no page or
log of the directory shows.
"""

from __future__ import annotations

import datetime
import json
import logging
from typing import TYPE_CHECKING, Any, Final

import aiohttp

from app import config
from app.directory import public, service
from app.directory.tables import PublicComparison

if TYPE_CHECKING:
    from collections.abc import Iterator

_LOGGER: Final = logging.getLogger(__name__)

LASTING: Final = datetime.timedelta(minutes=75)
"""How long a difference has to last to count: Whimsy builds the projects and services files once an hour, and the
directory every quarter of an hour."""

ASKED_FOR: Final = 30.0
"""How long Whimsy's copy of a file is waited for, in seconds."""

ONLY_HERE: Final = "only in the directory's"
ONLY_THERE: Final = "only in Whimsy's"


def differences(ours: Any, theirs: Any, path: str = "") -> Iterator[str]:
    """Where `ours` and `theirs` differ, as paths: a key one of them lacks, said so, and a value - a list whole - that
    differs. Equal where they are equal as JSON, whatever the order of a mapping's keys."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        for key in sorted(ours.keys() | theirs.keys()):
            where = f"{path}/{key}" if path else str(key)
            if key not in theirs:
                yield f"{where} ({ONLY_HERE})"
            elif key not in ours:
                yield f"{where} ({ONLY_THERE})"
            else:
                yield from differences(ours[key], theirs[key], where)
    elif ours != theirs or type(ours) is not type(theirs):
        yield path or "(the whole file)"


def lasting(row: PublicComparison, now: datetime.datetime) -> list[str]:
    """The differences of `row` that have lasted `LASTING` at `now`, in path order."""
    return sorted(path for path, first in row.seen.items() if now - datetime.datetime.fromisoformat(first) >= LASTING)


async def _whimsys(origin: str, name: str) -> Any:
    """Whimsy's copy of the file `name`, parsed. `aiohttp.ClientError`, `TimeoutError` or `ValueError` where it cannot
    be had."""
    timeout = aiohttp.ClientTimeout(total=ASKED_FOR)
    async with aiohttp.ClientSession(timeout=timeout) as session, session.get(f"{origin}/public/{name}") as answer:
        answer.raise_for_status()
        return json.loads(await answer.read())


def _compared(row: PublicComparison, found: Iterator[str], now: datetime.datetime) -> None:
    """`row` with what one comparison `found`: a place seen before keeps when it was first seen."""
    stamp = now.isoformat()
    row.seen = {path: row.seen.get(path, stamp) for path in found}
    row.failed = None
    if lasting(row, now):
        row.agrees_since = None
    elif row.agrees_since is None:
        row.agrees_since = now


async def compare(now: datetime.datetime | None = None) -> None:
    """Compare each public file with Whimsy's copy, and keep what was found (`PublicComparison`). Nothing without
    `whimsy.url`. A file the directory has not built, or whose copy Whimsy does not give, is recorded as not compared,
    and keeps what the last comparison found."""
    whimsy = config.get().whimsy
    if whimsy is None:
        return
    now = now or datetime.datetime.now(datetime.UTC)
    held = await service.get_public_comparisons()
    for name in public.FILES:
        row = held.get(name) or PublicComparison(name=name)
        row.checked_at = now
        ours = public.served(name)
        if ours is None:
            row.failed = "not built here"
        else:
            try:
                theirs = await _whimsys(whimsy.url, name)
            except (aiohttp.ClientError, TimeoutError, ValueError) as ex:
                # the kind and Whimsy's answer, never a body: it is a file of people
                _LOGGER.warning("public files: Whimsy's copy of %s could not be had: %s", name, type(ex).__name__)
                row.failed = f"Whimsy's copy could not be had: {type(ex).__name__}"
            else:
                _compared(row, differences(json.loads(ours.content), theirs), now)
        await service.save_public_comparison(row)
