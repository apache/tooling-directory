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
an hour, so a change either made shows in one file before the other. A difference is one pair of values at one
place: where either value changes, its time starts again, so a series of short lags at one place - a roster that grows
while Whimsy is an hour behind - is not taken for one that lasted. A place that agrees again is kept for `LASTING`, so
a difference that comes and goes still counts. What is kept is where the two differ - a path such as
`people/<uid>/name` - and since when, never what either holds: a value can be a person's name, which no page or log of
the directory shows, and the pair is kept only as a digest keyed for this process.

A file agrees from the first comparison in which nothing has lasted, and the agreement starts again after a comparison
could not be made for `GAP`: nothing was known in between.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import logging
import secrets
from typing import TYPE_CHECKING, Any, Final

import aiohttp

from app import config
from app.directory import public, service
from app.directory.tables import PublicComparison
from app.loop_lock import LoopLock

if TYPE_CHECKING:
    from collections.abc import Iterator

_LOGGER: Final = logging.getLogger(__name__)

LASTING: Final = datetime.timedelta(minutes=75)
"""How long a difference has to last to count: Whimsy builds the projects and services files once an hour, and the
directory every quarter of an hour."""

GAP: Final = 2 * LASTING
"""How long without a comparison makes an agreement start again."""

ASKED_FOR: Final = 30.0
"""How long Whimsy's copy of a file is waited for, in seconds."""

LARGEST: Final = 50_000_000
"""The most of Whimsy's copy of a file that is read, in bytes: the people file is a few megabytes."""

ONLY_HERE: Final = "only in the directory's"
ONLY_THERE: Final = "only in Whimsy's"

_KEY: Final = secrets.token_bytes(32)
"""What a pair of values is digested with: this process's alone, so that what is kept cannot be matched to a name. A
restart makes every difference start its time again."""

_COMPARING: Final = LoopLock()
"""One comparison at a time: two would each write rows read before the other wrote them."""


def _differing(ours: Any, theirs: Any, path: str = "") -> Iterator[tuple[str, Any, Any]]:
    """Where `ours` and `theirs` differ, with the two values there: a key one of them lacks, said so, and a value - a
    list whole - that differs. Equal where they are equal as JSON, whatever the order of a mapping's keys."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        for key in sorted(ours.keys() | theirs.keys()):
            where = f"{path}/{key}" if path else str(key)
            if key not in theirs:
                yield f"{where} ({ONLY_HERE})", ours[key], None
            elif key not in ours:
                yield f"{where} ({ONLY_THERE})", None, theirs[key]
            else:
                yield from _differing(ours[key], theirs[key], where)
    elif ours != theirs or type(ours) is not type(theirs):
        yield path or "(the whole file)", ours, theirs


def differences(ours: Any, theirs: Any) -> Iterator[str]:
    """Where `ours` and `theirs` differ, as paths (`_differing`)."""
    return (path for path, _ours, _theirs in _differing(ours, theirs))


def _digest(ours: Any, theirs: Any) -> str:
    return hmac.new(_KEY, json.dumps([ours, theirs], sort_keys=True).encode(), hashlib.sha256).hexdigest()


def lasting(row: PublicComparison, now: datetime.datetime) -> list[str]:
    """The differences of `row` that count at `now`, in path order: first seen `LASTING` ago or more, and seen within
    the last `LASTING`."""

    def counts(entry: dict[str, str]) -> bool:
        first, last = (datetime.datetime.fromisoformat(entry[key]) for key in ("first", "last"))
        return now - first >= LASTING and now - last < LASTING

    return sorted(path for path, entry in row.seen.items() if counts(entry))


async def _whimsys(origin: str, name: str) -> Any:
    """Whimsy's copy of the file `name`, parsed. `aiohttp.ClientError`, `TimeoutError` or `ValueError` where it cannot
    be had: no answer, one that is not 200 - a redirect is not followed - one larger than `LARGEST`, or one that is not
    JSON."""
    timeout = aiohttp.ClientTimeout(total=ASKED_FOR)
    url = f"{origin}/public/{name}"
    async with (
        aiohttp.ClientSession(timeout=timeout) as session,
        session.get(url, allow_redirects=False) as answer,
    ):
        if answer.status != 200:
            raise ValueError(f"answered {answer.status}")
        # to its end, a chunk at a time: one `read(n)` answers what has arrived, which is a file's first few
        # kilobytes, and parsing that fails on every file Whimsy serves
        body = bytearray()
        async for chunk in answer.content.iter_chunked(64 * 1024):
            body += chunk
            if len(body) > LARGEST:
                raise ValueError(f"larger than {LARGEST} bytes")
    return json.loads(body)


def _compared(row: PublicComparison, ours: Any, theirs: Any, now: datetime.datetime) -> None:
    """`row` with what one comparison of `ours` and `theirs` found. A difference keeps its first time while its pair of
    values stays; a place that agrees again is kept until it has not been seen for `LASTING`."""
    stamp = now.isoformat()
    seen: dict[str, dict[str, str]] = {}
    for path, mine, whimsys in _differing(ours, theirs):
        digest = _digest(mine, whimsys)
        before = row.seen.get(path)
        first = before["first"] if before and before.get("digest") == digest else stamp
        seen[path] = {"first": first, "last": stamp, "digest": digest}
    for path, entry in row.seen.items():
        if path not in seen and now - datetime.datetime.fromisoformat(entry["last"]) < LASTING:
            seen[path] = entry
    row.seen = seen
    gap = row.compared_at is None or now - row.compared_at > GAP
    row.compared_at = now
    row.failed = None
    if lasting(row, now):
        row.agrees_since = None
    elif row.agrees_since is None or gap:
        row.agrees_since = now


async def compare(now: datetime.datetime | None = None) -> None:
    """Compare each public file with Whimsy's copy, and keep what was found (`PublicComparison`), one comparison at a
    time. Nothing without `whimsy.url`. A file the directory has not built, or whose copy Whimsy does not give, is
    recorded as not compared, and keeps what the last comparison found."""
    whimsy = config.get().whimsy
    if whimsy is None:
        return
    now = now or datetime.datetime.now(datetime.UTC)
    async with _COMPARING:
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
                except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError) as ex:
                    # the kind of error, never a body: it is a file of people
                    _LOGGER.warning("public files: Whimsy's copy of %s could not be had: %s", name, type(ex).__name__)
                    row.failed = f"Whimsy's copy could not be had: {type(ex).__name__}"
                else:
                    _compared(row, json.loads(ours.content), theirs, now)
            await service.save_public_comparison(row)
