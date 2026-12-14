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

"""A page of the public files the directory publishes (`app.directory.public`), for anyone signed in: where each is,
what it lists, and when it last changed. The files themselves are anybody's (`app.public`)."""

from __future__ import annotations

import dataclasses
import datetime
from typing import TYPE_CHECKING, Final

import quart

from app import access, config
from app.directory import comparison, public
from app.directory import service as directory_service
from app.when import when

from . import CLIENT

if TYPE_CHECKING:
    from app.directory.tables import PublicComparison

LISTS: Final[dict[str, str]] = {
    public.AUTH: "The auth groups under ou=auth",
    public.GROUPS: "The unix groups under ou=groups, by uid",
    public.PEOPLE: "Every account: its public name, when it was made, and whether it may log in",
    public.PROJECTS: "The project groups: members and owners, and which are PMCs, committees and podlings",
    public.SERVICES: "The service groups under ou=services",
}
"""What each file lists, in the order of their names, as Whimsy's /public/ lists them: the order the page shows."""


@dataclasses.dataclass(frozen=True)
class Row:
    name: str
    lists: str
    changed_at: datetime.datetime | None
    """When what the file holds last changed; None for one not built."""
    built_at: datetime.datetime | None
    """When a build last made the file, changed or not; None where none has since the app started."""
    size: int | None
    compared: str | None
    """What the comparison with Whimsy last found (`app.directory.comparison`); None where nothing is compared."""


def _size(octets: int) -> str:
    """`octets` as a reader reads a file's size: in kB below a megabyte, as it rounds, else in MB."""
    kilo = max(1, round(octets / 1000))
    if kilo < 1000:
        return f"{kilo} kB"
    return f"{octets / 1_000_000:.1f} MB"


def _compared(row: PublicComparison | None, now: datetime.datetime) -> str | None:
    """What the comparison with Whimsy found of one file, in words; None where nothing is compared."""
    if config.get().whimsy is None:
        return None
    if row is None or row.compared_at is None:
        return "Not compared with Whimsy yet"
    if row.failed is not None:
        return f"Not compared with Whimsy since {when(row.compared_at)}"
    if row.agrees_since is not None:
        return f"Agrees with Whimsy since {when(row.agrees_since)}"
    count = len(comparison.lasting(row, now))
    return f"Differs from Whimsy in {count} place{'s' if count != 1 else ''}"


@CLIENT.route("/public-files")
async def public_files() -> str:
    await access.user_or_abort()
    now = datetime.datetime.now(datetime.UTC)
    compared = await directory_service.get_public_comparisons() if config.get().whimsy is not None else {}
    rows = []
    for name, lists in LISTS.items():
        held = public.served(name)
        rows.append(
            Row(
                name,
                lists,
                held.changed_at if held else None,
                public.built(name),
                len(held.content) if held else None,
                _compared(compared.get(name), now),
            )
        )
    return await quart.render_template(
        "public_files.html", rows=rows, size=_size, when=when, origin=config.get().base.public_url.rstrip("/")
    )
