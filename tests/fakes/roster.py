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

"""The roster, faked on loopback for the directory to ask over HTTP: the routes the directory's roster client asks
(`app.roster.client`), and nothing else of it. Its state is what those routes answer from - the change log, the
Incubator's register and whether it can be read, the record's documents, and the bodies section 1 lists as the
files have them and as the record last read has them - each as the client's own model takes it. It answers as the
roster's routes do (apache/tooling-agenda `app.roster.api`): the changes after a cursor, at most `limit` and never
more than a read answers; the register, or 503 where it cannot be read; every body of the record, by id; and the
current bodies, or 503 where committee-info cannot be read; and the alias table (`tests.fakes.aliases`). It checks no
JWT."""

from __future__ import annotations

import datetime
import json
import pathlib
import re
from typing import TYPE_CHECKING, Any, Final

import jsonschema
from aiohttp import web
from werkzeug.exceptions import BadRequest, ServiceUnavailable

from app.roster import client as roster
from app.roster.record import Body as RecordBody
from tests.fakes import aliases
from tests.fakes.cases import NOW
from tests.fakes.serving import Fake, json_answer, plain_answer

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pytest

FILES_UNREADABLE: Final = "committee-info cannot be read"
"""What `GET /api/roster/bodies` answers with 503."""

REGISTER_UNREADABLE: Final = "the Incubator's register cannot be read"
"""What `GET /api/roster/podlings` answers with 503, before why."""

_BODY_SCHEMA: Final = jsonschema.Draft202012Validator(
    json.loads((pathlib.Path(__file__).resolve().parents[2] / "schema" / "roster-1.4.json").read_text("utf-8"))
)


class RosterFake(Fake):
    def __init__(self) -> None:
        super().__init__()
        self.changes: dict[int, dict[str, Any]] = {}
        """The change log by id, each as `Change.document` writes it: the route answers id order."""
        self.podlings: list[dict[str, Any]] = []
        """The register, each podling as the route writes it, in the register's order."""
        self.unreadable: str | None = None
        """Why the register cannot be read, or None where it can."""
        self.bodies: dict[str, dict[str, Any]] = {}
        """Every body of the record by id, as its document: the route answers id order."""
        self.current: dict[str, Any] | None = None
        """The bodies section 1 lists, as the files have them now; None where committee-info cannot be read."""

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get("/api/roster/changes", self._changes, name="changes"),
            web.get("/api/roster/podlings", self._podlings, name="podlings"),
            web.get("/api/roster/record", self._record, name="record"),
            web.get("/api/roster/bodies", self._bodies, name="bodies"),
            web.get("/api/roster/aliases", self._aliases, name="aliases"),
        ]

    async def _aliases(self, request: web.Request) -> web.Response:
        return json_answer(200, aliases.table())

    async def _changes(self, request: web.Request) -> web.Response:
        try:
            after = _count(request, "after", 0)
            limit = _count(request, "limit", roster.CHANGES_PER_READ)
        except BadRequest as error:
            return plain_answer(error)
        if limit == 0:
            return plain_answer(BadRequest("limit is at least 1"))
        page = [self.changes[change_id] for change_id in sorted(self.changes) if change_id > after]
        return json_answer(200, page[: min(limit, roster.CHANGES_PER_READ)])

    async def _podlings(self, request: web.Request) -> web.Response:
        if self.unreadable is not None:
            return plain_answer(ServiceUnavailable(f"{REGISTER_UNREADABLE}: {self.unreadable}"))
        return json_answer(200, self.podlings)

    async def _record(self, request: web.Request) -> web.Response:
        if request.query.get("documents") != "true":
            # the index of the bodies, which no call of the client asks
            raise web.HTTPNotFound
        return json_answer(200, [self.bodies[body_id] for body_id in sorted(self.bodies)])

    async def _bodies(self, request: web.Request) -> web.Response:
        if self.current is None:
            return plain_answer(ServiceUnavailable(FILES_UNREADABLE))
        return json_answer(200, self.current)

    def refuse(self, status: int = 403, route: str | None = None) -> None:
        """Refuse `route`, or every route but the alias table: that one is anybody's, and the roster refuses nobody
        it (`roster_aliases` is `public`)."""
        if route == "aliases":
            raise ValueError("the roster refuses nobody the alias table")
        for name in [route] if route is not None else sorted(self.route_names - {"aliases"}):
            super().refuse(status, name)

    def unavailable(self, route: str | None = None) -> None:
        """Answer `route`, or every route but the register, 503 with the route's own message. The register's 503
        says why it cannot be read, which is `podlings_unreadable`'s to give."""
        if route == "podlings":
            raise ValueError("the register's 503 says why it cannot be read: podlings_unreadable(why)")
        for name in [route] if route is not None else sorted(self.route_names - {"podlings"}):
            super().unavailable(name)

    def unavailable_answer(self, route: str) -> web.Response:
        # the change log and the record have no 503 of their own: what the roster's `/api` answers for one with no
        # message
        return plain_answer(ServiceUnavailable(FILES_UNREADABLE if route == "bodies" else None))

    def change(self, **fields: Any) -> dict[str, Any]:
        """A change logged after every other: the next id, at `NOW` unless `at` says, and None for each field
        it may leave out that `fields` does not name. `ValueError` for a field the log has not, or a kind or
        a change the roster does not name."""
        unknown = (set(fields) - set(roster.Change.model_fields)) | ({"id"} & set(fields))
        if unknown:
            raise ValueError(f"the log has no {sorted(unknown)}, or the fake gives it")
        at = fields.pop("at", NOW)
        if at.utcoffset() is None:
            raise ValueError("the log writes each change's time in UTC")
        roster.Kind(fields["body_kind"])
        roster.What(fields["change"])
        optional = dict.fromkeys(("uid", "detail", "source", "by", "publication", "vote"))
        entry = roster.Change(
            id=max(self.changes, default=0) + 1, **{**optional, **fields}, at=at.astimezone(datetime.UTC)
        )
        return self._log(entry.document())

    def body(self, document: Mapping[str, Any]) -> dict[str, Any]:
        """A body of the record, under its id, as the record keeps its document: validated by the roster's
        model and against schema/roster-1.4.json, and read by the client's."""
        kept = RecordBody.model_validate(document).document()
        _BODY_SCHEMA.validate(kept)
        roster.Body.model_validate(kept)
        self.bodies[str(kept["id"])] = kept
        return kept

    def lists(self, *documents: Mapping[str, Any]) -> dict[str, Any]:
        """The bodies section 1 lists now, each a record document and listed under its name, as the route writes
        them (`current_bodies`): nothing beside them - no address of a person, no reporting schedule, no rename."""
        bodies = [
            {**RecordBody.model_validate(document).document(), "listed_as": document["name"]} for document in documents
        ]
        self.current = {
            "bodies": bodies,
            "written": {},
            "reporting": {"periods": {}, "next_month": [], "yaml": []},
            "renamed": [],
        }
        return self.current

    def podlings_unreadable(self, why: str) -> None:
        """The register cannot be read, for the reason its reader gave."""
        self.unreadable = why

    def _log(self, entry: dict[str, Any]) -> dict[str, Any]:
        self.changes[entry["id"]] = entry
        return entry


def _count(request: web.Request, name: str, default: int) -> int:
    value = request.query.get(name)
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,18}", value):
        raise BadRequest(f"{name} is a whole number")
    return int(value)


def roster_at(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """Have the roster's client ask at `url`: another fake, or a url nothing answers at (`serving.nowhere`)."""
    from app import config

    monkeypatch.setattr(config.get().roster, "url", url)
