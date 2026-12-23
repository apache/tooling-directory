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

"""The roster's fake changed by a test, asked through the client as the directory asks it: what each state answers,
each change refused that the route would not write, and each route made to answer otherwise."""

from __future__ import annotations

import datetime
import json

import jsonschema
import pydantic
import pytest
from asfauthz.quart import service_http

from app import config
from app.roster import client as roster
from tests.fakes import aliases
from tests.fakes.cases import NOW
from tests.fakes.serving import ask


@pytest.fixture
def asked(app, roster_fake):
    """The roster's client asking the fake, at the url the app's configuration gives it."""
    return roster_fake


def _joined(fake, uid: str, **fields) -> dict:
    return fake.change(
        body_id="arbustum", body_kind="pmc", body_name="Arbustum", change="committer-joined", uid=uid, **fields
    )


async def test_a_roster_that_knows_nothing_answers_no_change_podling_or_body_and_cannot_read_the_files(asked) -> None:
    assert (await roster.changes(), await roster.podlings(), await roster.record()) == ([], [], [])
    with pytest.raises(service_http.UnavailableError, match="committee-info cannot be read"):
        await roster.current_bodies()


async def test_changes_are_logged_under_the_next_id_at_the_pinned_time_and_paged_as_the_route_pages_them(
    asked,
) -> None:
    first = _joined(asked, "ana", source="api", by="bt")
    for uid in ("bea", "cy"):
        _joined(asked, uid)

    assert first == {
        "id": 1,
        "body_id": "arbustum",
        "body_kind": "pmc",
        "body_name": "Arbustum",
        "change": "committer-joined",
        "uid": "ana",
        "detail": None,
        "source": "api",
        "by": "bt",
        "publication": None,
        "vote": None,
        "at": "2025-04-01T12:00:00Z",
    }
    assert [change.id for change in await roster.changes()] == [1, 2, 3]
    assert [change.uid for change in await roster.changes(after=1, limit=1)] == ["bea"]
    assert await roster.changes(after=3) == []
    assert (await roster.changes())[0].at == NOW


@pytest.mark.parametrize(
    "fields",
    [{"id": 7}, {"when": NOW}, {"change": "promoted"}, {"body_kind": "guild"}, {"at": datetime.datetime(2025, 4, 1)}],
    ids=["an-id", "a-field-the-log-has-not", "a-change-it-does-not-name", "a-kind-it-does-not-name", "a-naive-time"],
)
def test_a_change_the_log_would_not_hold_is_refused(roster_fake, fields) -> None:
    change = {"body_id": "arbustum", "body_kind": "pmc", "body_name": "Arbustum", "change": "joined", **fields}

    with pytest.raises(ValueError):
        roster_fake.change(**change)

    assert roster_fake.changes == {}


async def test_bodies_put_in_any_order_are_answered_in_id_order_as_the_record_keeps_them(asked) -> None:
    asked.body({"id": "zephyr", "kind": "pmc", "name": "Zephyr", "established": "2019-02", "committers": []})
    asked.body({"id": "arbustum", "kind": "pmc", "name": "Arbustum", "former": []})

    record = await roster.record()

    assert [body.id for body in record] == ["arbustum", "zephyr"]
    assert (record[0].committers, record[1].committers) == (None, ()), "untracked, and tracked with none"
    answer = await ask(asked.url, "GET /api/roster/record?documents=true")
    assert [sorted(document) for document in answer.body] == [
        ["id", "kind", "name", "pmc", "schema"],
        ["committers", "established", "id", "kind", "name", "pmc", "schema"],
    ], "an empty history is left out, and the schema written, as the record writes a document"


@pytest.mark.parametrize(
    ("document", "refused"),
    [
        ({"id": "arbustum", "kind": "pmc", "name": "Arbustum", "reports_to": "president"}, pydantic.ValidationError),
        ({"id": "arbustum", "kind": "pmc", "name": "Arbustum", "chairman": "bt"}, pydantic.ValidationError),
        ({"id": "Arbustum", "kind": "pmc", "name": "Arbustum"}, pydantic.ValidationError),
    ],
    ids=["a-line-on-a-pmc", "a-key-it-has-not", "an-id-it-cannot-have"],
)
def test_a_body_the_record_would_not_hold_is_refused(roster_fake, document, refused) -> None:
    with pytest.raises((refused, jsonschema.ValidationError)):
        roster_fake.body(document)

    assert roster_fake.bodies == {}


async def test_a_page_is_never_longer_than_one_read_answers_whatever_the_limit(roster_fake, monkeypatch) -> None:
    """The route answers at most `CHANGES_PER_READ` changes, whatever `limit` asks for: asked here as a plain
    request, since the client caps its own `limit` before it asks."""
    monkeypatch.setattr(roster, "CHANGES_PER_READ", 2)
    for uid in ("ana", "bea", "cy"):
        _joined(roster_fake, uid)

    answer = await ask(roster_fake.url, "GET /api/roster/changes?after=0&limit=50")

    assert [change["id"] for change in answer.body] == [1, 2]


async def test_a_register_that_cannot_be_read_is_unavailable_with_why(asked) -> None:
    asked.podlings_unreadable("[Errno 2] No such file or directory: '/nonexistent/incubator/podlings.xml'")

    with pytest.raises(service_http.UnavailableError, match="cannot be read: \\[Errno 2\\] No such file") as raised:
        await roster.podlings()

    assert raised.value.answered


async def test_one_route_refused_or_unavailable_leaves_the_others_answering(asked) -> None:
    _joined(asked, "ana")
    asked.refuse(route="changes")
    asked.unavailable(route="record")

    with pytest.raises(service_http.RefusedError) as refused:
        await roster.changes()
    with pytest.raises(service_http.UnavailableError, match="503 Service Unavailable"):
        await roster.record()

    assert refused.value.status == 403
    assert await roster.podlings() == []


async def test_every_route_unavailable_says_each_route_s_own_message_and_leaves_the_register_to_say_why(
    asked,
) -> None:
    asked.unavailable()

    answers = [await ask(asked.url, f"GET /api/roster/{route}") for route in ("bodies", "changes", "podlings")]

    assert [(answer.status, answer.body) for answer in answers] == [
        (503, "503 Service Unavailable: committee-info cannot be read"),
        (
            503,
            "503 Service Unavailable: The server is temporarily unable to service your request due to maintenance"
            " downtime or capacity problems. Please try again later.",
        ),
        (200, []),
    ]


def test_the_register_is_not_made_unavailable_without_why(roster_fake) -> None:
    """The route says why the register cannot be read, every time (the roster's `roster_podlings`)."""
    with pytest.raises(ValueError, match="podlings_unreadable"):
        roster_fake.unavailable("podlings")


async def test_the_index_of_the_record_is_not_served_and_reaches_its_route_as_a_404(roster_fake) -> None:
    answer = await ask(roster_fake.url, "GET /api/roster/record")

    assert answer.status == 404
    assert roster_fake.reached == ["record"]


async def test_the_alias_table_is_answered_from_the_copy_and_kept_in_the_app_s_state_directory(asked) -> None:
    """The fake answers the copy, and a directory that cannot ask has it kept. That the copy is the roster's is the
    workflow's to say (`.github/workflows/aliases.yml`)."""
    answer = await ask(asked.url, "GET /api/roster/aliases")

    assert (answer.status, answer.body) == (200, aliases.table())
    assert answer.body["offices"]["rai"] == ["Responsible AI", "Responsible AI Advisory Committee"]
    kept = config.get().base.state_dir_path / aliases.KEPT
    assert json.loads(kept.read_text("utf-8")) == aliases.table()


async def test_refusing_every_route_leaves_the_alias_table_answered(asked) -> None:
    """The roster refuses nobody the alias table, so a fake refusing everything does not either."""
    asked.refuse()

    answers = [await ask(asked.url, f"GET /api/roster/{route}") for route in ("changes", "aliases")]

    assert [answer.status for answer in answers] == [403, 200]
    with pytest.raises(ValueError, match="refuses nobody"):
        asked.refuse(route="aliases")
