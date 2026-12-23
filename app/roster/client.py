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

"""How the directory asks the roster: the documents its API answers, over HTTP at `roster.url`, and nothing else of
it. The calls of BAT's roster client that the directory makes, with BAT's in-process form left out: each answers
exactly what the route of the same name answers, and checks the answer as BAT's client checks it.

A route that refuses the request is `RefusedError`, which is not an `UnavailableError`: the change log answers 403
to anyone but the Secretary, an admin or a service it lets in. A request presents a JWT signed as the directory
(`asfauthz.quart.service_callers`), which the roster lets in.

The roster's words come with it - a body's `Kind`, the `VACANT` uid and a change's `What` (`app.roster.record`) -
and a podling's shape (`app.roster.podling_documents`), since what a document spells them as is part of what
this answers.
"""

from __future__ import annotations

import dataclasses
import datetime  # noqa: TC003 - pydantic reads the annotations at runtime
import itertools
from typing import Any, Final

import pydantic
from asfauthz.quart import optional
from asfauthz.quart.service_http import (
    RefusedError,  # the same class too: a route that refuses the request
    Remote,
    UnavailableError,  # the same class, caught however the roster was asked
    remote,
)

from app.aliases import CommitteeAliases
from app.roster.podling_documents import Podling
from app.roster.record import VACANT, Kind, What
from app.roster.record import Body as _RecordBody

__all__ = [
    "CHANGES_PER_READ",
    "VACANT",
    "Body",
    "Change",
    "Former",
    "Kind",
    "Membership",
    "Podling",
    "RefusedError",
    "UnavailableError",
    "What",
    "aliases",
    "changes",
    "current_bodies",
    "podlings",
    "record",
]


def _roster() -> Remote:
    """The roster at its url, which the directory's configuration requires (`AppConfig.roster`)."""
    return optional.unwrap(
        remote("roster"), "the roster's url is not set: the directory asks the roster over HTTP alone"
    )


CHANGES_PER_READ: Final[int] = 1000
"""The most changes one read answers: the log only grows, and a reader at its start would take it whole."""


def _answered[T](adapter: pydantic.TypeAdapter[T], answer: object) -> T:
    """What a route answered, as its model reads it; `UnavailableError` where it is not what the
    route answers, as for a body that does not parse (`service_http.outcome`)."""
    try:
        return adapter.validate_python(answer)
    except pydantic.ValidationError as error:
        # where and what, never the value: an answer holds people's names and addresses, and this reaches the log
        wrong = "; ".join(
            f"{'.'.join(str(part) for part in found['loc'])}: {found['msg']}"
            for found in error.errors(include_input=False, include_url=False)
        )
        raise UnavailableError(f"the roster answered what its route does not: {wrong}") from error


def _as_the_route_writes(answer: object) -> dict[str, Any]:
    """`answer`, where the route could have written it; `UnavailableError` where it could not."""
    document = _answered(_CURRENT, answer).document()
    ids = [body["id"] for body in document["bodies"]]
    if document != answer or len(set(ids)) != len(ids):
        raise UnavailableError("the roster answered what its route does not: the bodies, not as it writes them")
    return document


class Change(pydantic.BaseModel):
    """One entry of the roster's change log (the roster's `app/roster/change_feed.py`): what changed, for a
    consumer to act on. `id` is the cursor."""

    model_config = pydantic.ConfigDict(frozen=True)

    id: int
    body_id: str
    body_kind: str
    body_name: str
    change: str
    uid: str | None
    detail: str | None
    source: str | None
    by: str | None
    publication: str | None
    vote: str | None
    at: datetime.datetime

    def document(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


async def changes(after: int = 0, limit: int = CHANGES_PER_READ) -> list[Change]:
    """`GET /api/roster/changes?after=<id>&limit=<n>`: the changes after the one with id `after`, in the
    order the roster made them, at most `limit` of them. A reader with `limit` back reads again.
    `ValueError` for an `after` below 0 or a `limit` below 1, which the route refuses (400), either way.

    Over HTTP it is the Secretary's and an admin's to read: `RefusedError` (403) for anyone else. A page that
    is longer than `limit`, out of order or not after `after` is `UnavailableError`: carried out, it would
    apply a change twice, or move the reader's place back."""
    if after < 0 or limit < 1:
        raise ValueError(f"the changes after {after}, at most {limit}: after is at least 0, and limit at least 1")
    limit = min(limit, CHANGES_PER_READ)
    answer = await _roster().get("api", "roster", "changes", params={"after": after, "limit": limit})
    return _a_page(_answered(_CHANGES, answer), after, limit)


_CHANGES: Final = pydantic.TypeAdapter(list[Change])


def _a_page(page: list[Change], after: int, limit: int) -> list[Change]:
    """`page`, where it is what the route answers after `after`, at most `limit` of them: each id after the
    one before it, the first after `after`."""
    ids = [after, *(change.id for change in page)]
    if len(page) > limit or any(later <= earlier for earlier, later in itertools.pairwise(ids)):
        raise UnavailableError(
            f"the roster answered what its route does not: ids {ids[1:]} for at most {limit} after {after}"
        )
    return page


class Membership(pydantic.BaseModel):
    """Somebody on a body's PMC, or among its committers, as a record document has them."""

    model_config = pydantic.ConfigDict(frozen=True, extra="ignore")

    uid: str
    joined: str | None = None
    """The day they joined, `YYYY-MM-DD`; `before-tracking` for a committer reporter.apache.org had before it
    began tracking when; absent where nothing records when."""
    left: str | None = None
    """The day they left, where they have: absent for somebody on it now."""

    @property
    def current(self) -> bool:
        return self.left is None


class Former(pydantic.BaseModel):
    """An id and a name a body had before it was renamed, as a record document has them."""

    model_config = pydantic.ConfigDict(frozen=True, extra="ignore")

    id: str
    name: str


class Body(pydantic.BaseModel):
    """One body of the record, as a reader outside the roster reads its document: what it is, who chairs
    or holds it, whom an office reports to, who is on it, whether and how it ended, and what it was called
    before. The document holds more, which a reader that needs it adds here."""

    model_config = pydantic.ConfigDict(frozen=True, extra="ignore")

    id: str
    kind: Kind
    name: str
    chair: str | None = None
    holder: str | None = None
    reports_to: str | None = None
    """The body an office reports to, where a decision the roster read set the line (`record.Body.reports_to`)."""
    retired: str | None = None
    merged_into: str | None = None
    pmc: tuple[Membership, ...] = ()
    committers: tuple[Membership, ...] | None = None
    former: tuple[Former, ...] = ()

    @property
    def current(self) -> bool:
        return self.retired is None

    def members(self) -> list[str]:
        """The uids on the PMC now."""
        return [m.uid for m in self.pmc if m.current]


async def record() -> list[Body]:
    """Every body of the record, current and ended, as the record holds it now - not the files, which
    `current_bodies` reads until the roster is of record.

    `GET /api/roster/record?documents=true` answers it; `GET /api/roster/record` answers an index of the
    bodies. Over HTTP it asks the first."""
    return _answered(_BODIES, await _roster().get("api", "roster", "record", params={"documents": "true"}))


_BODIES: Final = pydantic.TypeAdapter(list[Body])


async def current_bodies() -> dict[str, Any]:
    """`GET /api/roster/bodies`: every body section 1 lists today, and what the files say beside them.
    `UnavailableError` for the route's 503: committee-info cannot be read into a record.

    Over HTTP, an answer the route does not write is `UnavailableError` too: a key it does not write, a null
    where it leaves the key out, `reporting.yaml` out of order, or a body twice."""
    return _as_the_route_writes(await _roster().get("api", "roster", "bodies"))


class _Exact(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid", frozen=True)


class _Written(_Exact):
    name: str
    email: str


class _Listed(_RecordBody):
    """A body as `GET /api/roster/bodies` writes it: its document, and what the route puts beside it."""

    listed_as: str
    private_list: str | None = None
    dev_list: str | None = None
    list_subdomain: str | None = None
    title: str | None = None
    without_account: _Written | None = None


class _NextMonth(_Exact):
    name: str
    remark: str | None = None


class _Reporting(_Exact):
    periods: dict[str, list[str]]
    next_month: list[_NextMonth]
    yaml: list[str]


class _Renamed(_Exact):
    id: str
    name: str
    former: list[str]


class _Current(_Exact):
    bodies: list[_Listed]
    written: dict[str, _Written]
    reporting: _Reporting
    renamed: list[_Renamed]

    def document(self) -> dict[str, Any]:
        """This, written as `bodies.Current.document` writes it."""
        return {
            "bodies": [body.document() for body in self.bodies],
            "written": {uid: person.model_dump() for uid, person in self.written.items()},
            "reporting": {
                "periods": self.reporting.periods,
                "next_month": [entry.model_dump(exclude_none=True) for entry in self.reporting.next_month],
                "yaml": sorted(set(self.reporting.yaml)),
            },
            "renamed": [renamed.model_dump() for renamed in self.renamed],
        }


_CURRENT: Final = pydantic.TypeAdapter(_Current)


async def podlings() -> list[Podling]:
    """`GET /api/roster/podlings`: every podling the Incubator's register holds, incubating or not. Raises
    `UnavailableError` where the route answers 503: the register cannot be read, with why, as the route says it."""
    return _answered(_PODLINGS, await _roster().get("api", "roster", "podlings"))


_PODLINGS: Final = pydantic.TypeAdapter(list[Podling])


async def aliases() -> dict[str, Any]:
    """`GET /api/roster/aliases`: the alias table, `{committees, offices, tlps}`, each `{id: name or [names]}`.
    Asked with no credential: the route is anybody's, and the directory asks it before it serves the keys a
    credential of its own is checked against (`app.alias_table`)."""
    answer = await dataclasses.replace(_roster(), credential=None).get("api", "roster", "aliases")
    return _answered(_ALIAS_TABLE, answer).model_dump(include={"committees", "offices", "tlps"})


_ALIAS_TABLE: Final = pydantic.TypeAdapter(CommitteeAliases)
