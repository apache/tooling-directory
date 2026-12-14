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
from typing import Final

import quart

from app import access, config
from app.directory import public

from . import CLIENT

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


def _size(octets: int) -> str:
    """`octets` as a reader reads a file's size: in kB below a megabyte, as it rounds, else in MB."""
    kilo = max(1, round(octets / 1000))
    if kilo < 1000:
        return f"{kilo} kB"
    return f"{octets / 1_000_000:.1f} MB"


def _when(at: datetime.datetime) -> str:
    """A time as the design book writes one (chapter 07): absolute, with the zone - `Mon 14 Dec 2026, 20:16 UTC`."""
    at = at.astimezone(datetime.UTC)
    return f"{at:%a} {at.day} {at:%b %Y, %H:%M} UTC"


@CLIENT.route("/public-files")
async def public_files() -> str:
    await access.user_or_abort()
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
            )
        )
    return await quart.render_template(
        "public_files.html", rows=rows, size=_size, when=_when, origin=config.get().base.public_url.rstrip("/")
    )
