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
from typing import TYPE_CHECKING, Final

import quart

from app import access, config
from app.directory import public

from . import CLIENT

if TYPE_CHECKING:
    import datetime

LISTS: Final[dict[str, str]] = {
    public.PEOPLE: "Every account: its public name, when it was made, and whether it may log in",
    public.GROUPS: "The unix groups under ou=groups, by uid",
    public.PROJECTS: "The project groups: members and owners, and which are PMCs, committees and podlings",
    public.SERVICES: "The service groups under ou=services",
    public.AUTH: "The auth groups under ou=auth",
}
"""What each file lists, in the order Whimsy's /public/ has them."""


@dataclasses.dataclass(frozen=True)
class Row:
    name: str
    lists: str
    changed_at: datetime.datetime | None
    """When the file last changed; None for one not built yet."""
    size: int | None


def _size(octets: int) -> str:
    """`octets` as a reader reads a file's size: in kB below a megabyte, else in MB."""
    if octets < 1_000_000:
        return f"{max(1, round(octets / 1000))} kB"
    return f"{octets / 1_000_000:.1f} MB"


@CLIENT.route("/public-files")
async def public_files() -> str:
    await access.user_or_abort()
    rows = []
    for name, lists in LISTS.items():
        held = public.served(name)
        rows.append(Row(name, lists, held.changed_at if held else None, len(held.content) if held else None))
    return await quart.render_template(
        "public_files.html", rows=rows, size=_size, origin=config.get().base.public_url.rstrip("/")
    )
