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

"""The roster record: one document per body. What is here is facts and nothing else - a person is a uid, a date is
ISO, a body is an id. schema/roster-1.4.json is the strict form of the same shape.

The roster's own module (apache/tooling-agenda `app/roster/record.py`), as far as the directory reads a
document: what the roster's routes answer is checked against it (`app.roster.client`).
"""

from __future__ import annotations

import datetime
import enum
from typing import Annotated, Final

import pydantic

SCHEMA_MAJOR: Final[int] = 1
SCHEMA_MINOR: Final[int] = 4

VACANT: Final[str] = "notinavail"
"""The uid a chair or an office nobody holds is written with."""

BEFORE_TRACKING: Final[str] = "before-tracking"
"""A membership that predates the tracking of it - reporter's `0`, said rather than dated as 1970."""


def _a_real_day(value: str) -> str:
    """The pattern says the shape; this says it is a day the calendar has - not 2026-13-45."""
    datetime.date.fromisoformat(value if len(value) == 10 else f"{value}-01")
    return value


def _joined(value: str) -> str:
    return value if value == BEFORE_TRACKING else _a_real_day(value)


Id = Annotated[str, pydantic.StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]*$")]
"""A body's id, as schema/roster-1.4.json has it. The model is the stricter of the two, so a document the model
accepts the schema accepts: the fake roster checks a body against both (`tests.fakes.roster`)."""
Uid = Annotated[str, pydantic.StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]*$")]
Name = Annotated[str, pydantic.StringConstraints(min_length=1)]
DAY_PATTERN: Final[str] = r"^\d{4}-\d{2}-\d{2}$"
DAY_OR_MONTH_PATTERN: Final[str] = r"^\d{4}-\d{2}(-\d{2})?$"
Day = Annotated[str, pydantic.StringConstraints(pattern=DAY_PATTERN), pydantic.AfterValidator(_a_real_day)]
DayOrMonth = Annotated[
    str, pydantic.StringConstraints(pattern=DAY_OR_MONTH_PATTERN), pydantic.AfterValidator(_a_real_day)
]
Joined = Annotated[
    str,
    pydantic.StringConstraints(pattern=r"^(\d{4}-\d{2}-\d{2}|before-tracking)$"),
    pydantic.AfterValidator(_joined),
]


class Kind(enum.StrEnum):
    PMC = "pmc"
    BOARD_COMMITTEE = "board-committee"
    PRESIDENTS_COMMITTEE = "presidents-committee"
    EXECUTIVE_OFFICE = "executive-office"
    ADDITIONAL_OFFICE = "additional-office"
    BOARD = "board"
    """The Board of Directors, its directors on `pmc`. Since 1.1."""

    @property
    def is_office(self) -> bool:
        return self in (Kind.EXECUTIVE_OFFICE, Kind.ADDITIONAL_OFFICE)


class What(enum.StrEnum):
    """What changed in a body, as the roster's change log (the roster's `app/roster/change_feed.py`) says it.
    Here, beside `Kind`, so that a reader of the log can name a change without importing the module that writes
    it."""

    ESTABLISHED = "established"
    ENDED = "ended"
    """`detail` is the body it was merged into, for a merge. Empty where no target is known: a retirement to
    the Attic, a resolution that names none, or a target the roster does not hold - and for a PMC that
    became an office."""
    RENAMED = "renamed"
    """`detail` is the id it had."""
    CHAIR = "chair"
    HOLDER = "holder"
    JOINED = "joined"
    """As a member: of a PMC or a committee, or a director on the board."""
    LEFT = "left"
    COMMITTER_JOINED = "committer-joined"
    COMMITTER_LEFT = "committer-left"


class _Strict(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid", validate_assignment=True)


class Schema(_Strict):
    major: int = SCHEMA_MAJOR
    minor: int = SCHEMA_MINOR


class Membership(_Strict):
    """One person on a PMC, or committing to its project, from `joined` until `left`."""

    uid: Uid
    joined: Joined | None = None
    """`YYYY-MM-DD`, or `before-tracking`. None where nothing records when - which committee-info.txt
    never does for a committer, since it has none."""
    left: Day | None = None
    """Absent while they are still on it. The day they left, where the write that took them off said
    so; a departure inferred from two snapshots has no day, and is not given one."""

    @property
    def current(self) -> bool:
        return self.left is None


class Former(_Strict):
    """What a renamed body was called, and the day it stopped being called that."""

    id: Id
    name: Name
    until: Day | None = None
    """The rename's date. None where the record does not date it: `:previous_name:` never did."""


class Body(_Strict):
    """A committee, or an office. One document each, current or ended."""

    schema_: Schema = pydantic.Field(default_factory=Schema, alias="schema")
    id: Id
    kind: Kind
    name: Name
    chair: Uid | None = None
    """The chair's uid, for a committee. None where the file names nobody, or nobody with an account."""
    holder: Uid | None = None
    """The holder's uid, for an office."""
    established: DayOrMonth | None = None
    """`YYYY-MM-DD`, or `YYYY-MM` where only the month is known."""
    retired: DayOrMonth | None = None
    merged_into: Id | None = None
    """The body that took the works on, for a merge. Absent for a retirement to the Attic."""
    office_since: DayOrMonth | None = None
    """The day a committee became the office it is now: the board ended the one and created the other
    under one id. `established` stays the committee's. Since 1.2."""
    site: str | None = None
    mail: Annotated[str, pydantic.StringConstraints(min_length=1)] | None = None
    """Where the body's mail goes, as committee-info.yaml's `:mail` writes it, kept as written: the private list's
    address, or the mail domain the body's lists are on (`mail_lists`).
    Absent where nothing says, and the lists are named from the site. Since 1.3."""
    reports_to: Id | None = None
    """The body an office's holder reports to, as the board's newest adopted decision on it set the line:
    `board` for the board, or the id of another office - `president` for the President. An office only, and
    absent where no decision the roster read set one - not the same as reporting to nobody. Since 1.4."""
    reports_to_since: Day | None = None
    """The day of the meeting whose decision set `reports_to`: a line from an earlier meeting, laid over
    the record after it, does not replace it. Only beside `reports_to`. Since 1.4."""
    description: str | None = None
    comment: str | None = None
    pmc: list[Membership] = pydantic.Field(default_factory=list)
    committers: list[Membership] | None = None
    """None where committers are not tracked for this body yet - not the same as a project with none."""
    former: list[Former] = pydantic.Field(default_factory=list)

    model_config = pydantic.ConfigDict(extra="forbid", populate_by_name=True, validate_assignment=True)

    @pydantic.model_validator(mode="after")
    def _a_line_is_an_offices(self) -> Body:
        if self.reports_to is not None and not self.kind.is_office:
            raise ValueError(f"{self.id} is a {self.kind}, and only an office has a reporting line")
        if self.reports_to_since is not None and self.reports_to is None:
            raise ValueError(f"{self.id} says when its line was set, and has no line")
        return self

    @property
    def current(self) -> bool:
        return self.retired is None

    def members(self) -> list[str]:
        """The uids on the PMC now."""
        return [m.uid for m in self.pmc if m.current]

    def document(self) -> dict[str, object]:
        """The wire form. Absent means absent: nothing unset is written, nor an empty history, nor a
        PMC roster on an office."""
        document = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        if not document.get("former"):
            document.pop("former", None)
        if self.kind.is_office and not document.get("pmc"):
            document.pop("pmc", None)
        return document
