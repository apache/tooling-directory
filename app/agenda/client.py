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

"""The directory's client of BAT core, over HTTP with the directory's JWT (`asfauthz.quart.service_http`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal, cast

from asfauthz.quart import optional
from asfauthz.quart.service_http import RefusedError, Remote, UnavailableError, remote

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["STANDINGS", "RefusedError", "Standing", "UnavailableError", "public_names", "standing"]

type Standing = Literal["member", "emeritus", "deceased"]
"""Where members.txt lists somebody: among the active members, the emeritus ones, or the deceased."""

STANDINGS: Final[frozenset[str]] = frozenset({"member", "emeritus", "deceased"})


def _agenda() -> Remote:
    """BAT core at its url, which the directory's configuration requires (`AppConfig.agenda`)."""
    return optional.unwrap(remote("agenda"), "BAT core's url is not set: the directory asks it over HTTP alone")


async def standing(uid: str) -> Standing | None:
    """`GET /api/people/<uid>/standing`: where members.txt lists the person, or None where it does not.
    `UnavailableError` where BAT cannot say - its 503, no answer, or an answer its route does not write - and
    `RefusedError` where it refuses the directory."""
    answer = await _agenda().get("api", "people", uid, "standing")
    held = answer.get("standing", ...) if isinstance(answer, dict) else ...
    if held is not None and held not in STANDINGS:
        raise UnavailableError("BAT answered a standing its route does not write")
    return cast("Standing | None", held)


async def public_names() -> Mapping[str, str]:
    """`GET /api/people/public-names`: the public name iclas.txt gives each account, by uid. `UnavailableError` where
    BAT cannot say - its 503, no answer, or an answer its route does not write - and `RefusedError` where it refuses
    the directory."""
    answer = await _agenda().get("api", "people", "public-names")
    names = answer.get("public_names") if isinstance(answer, dict) else None
    if not isinstance(names, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in names.items()):
        raise UnavailableError("BAT answered public names its route does not write")
    return names
