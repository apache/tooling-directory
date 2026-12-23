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

"""The directory with the roster asked over HTTP: each place it asks the roster, answered by the roster's fake on
loopback (`tests.fakes.roster`), and what each does where the roster does not answer or refuses the request -
nothing at the url, or the fake made to answer so."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import bonsai
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from asfauthz.quart import service_http

from app import config, directory
from app.directory import audit, drift, roles, write
from app.directory import service as directory_service
from app.directory.tables import DirectoryAudit
from app.roster import client as roster_client
from tests.fakes.cases import holding, ldap_at
from tests.fakes.ldap import Server, person_dn, stand_in
from tests.fakes.roster import roster_at
from tests.fakes.serving import nowhere

if TYPE_CHECKING:
    from tests.fakes.roster import RosterFake


@pytest.fixture
def with_ldap(monkeypatch) -> None:
    """LDAP configured, and in memory and empty (`tests.fakes.ldap`): the app's first reading runs beside the test
    once LDAP is configured, and against a host that does not resolve it held the loop for the resolver's timeout."""
    monkeypatch.setattr(
        config.get(), "ldap", config.LDAPConfig(uri="ldap://example.invalid", binddn="cn=test", bindpw="")
    )
    stand_in(monkeypatch, Server())


@pytest.fixture
def record(roster_fake) -> None:
    """bt chairs Arbustum, the one PMC."""
    roster_fake.body({"id": "arbustum", "kind": "pmc", "name": "Arbustum", "chair": "bt", "pmc": [{"uid": "bt"}]})


@pytest.fixture
def secretary(monkeypatch) -> None:
    """dle holds the Secretary's role where the directory's routes check it (`app.directory.roles`)."""
    holding(monkeypatch, secretaries=("dle",))


def _log(roster_fake: RosterFake, *uids: str) -> list[int]:
    """A committer joining Arbustum per uid, as the roster logs it, and their ids."""
    return [
        roster_fake.change(
            body_id="arbustum", body_kind="pmc", body_name="Arbustum", change="committer-joined", uid=uid
        )["id"]
        for uid in uids
    ]


def _asked(roster_fake: RosterFake, route: str) -> list[str]:
    """What the roster was asked at `route`. Not every request: the app's startup reads the roles in the background
    (`app.tasks.setup`), which asks `bodies` at a moment no test fixes."""
    return [asked for asked, reached in zip(roster_fake.asked, roster_fake.reached, strict=True) if reached == route]


@pytest.fixture
def carried(monkeypatch) -> list[str | None]:
    """Each change the directory carries out, by uid, rather than written to LDAP."""
    uids: list[str | None] = []

    async def carry_out(change: Any) -> None:
        uids.append(change.uid)

    monkeypatch.setattr(write, "carry_out", carry_out)
    return uids


# --- the catch-up: `changes` ------------------------------------------------------------------------


async def test_the_directory_catches_up_on_the_log_over_http(running_app, roster_fake, with_ldap, carried) -> None:
    ids = _log(roster_fake, "first", "second", "third")

    async with running_app.app_context():
        await directory.catch_up()

    assert carried == ["first", "second", "third"]
    assert _asked(roster_fake, "changes") == [
        "GET /api/roster/changes?after=0&limit=1000",
        f"GET /api/roster/changes?after={ids[-1]}&limit=1000",
    ]
    assert (await directory_service.get_roster_cursor(directory.CONSUMER)).applied_through == ids[-1]


@pytest.fixture(params=["unavailable", "refused"])
def roster_that_cannot(request, roster_fake) -> tuple[str, type[Exception]]:
    """A roster url the change log cannot be read at, and what the client raises there: nothing answers, or
    the roster refuses - the log is the Secretary's, an admin's and the services', and the fake checks no JWT.
    Either way the log holds a change, for a catch-up to stop before."""
    _log(roster_fake, "first")
    if request.param == "unavailable":
        return nowhere(), service_http.UnavailableError
    roster_fake.refuse()
    return roster_fake.url, service_http.RefusedError


async def test_a_roster_that_cannot_answer_stops_the_catch_up_where_it_was_and_is_raised(
    running_app, with_ldap, carried, roster_that_cannot, monkeypatch
) -> None:
    """Raised, for whoever woke it to record: its place stays where it was, and the next catch-up starts there."""
    url, raised = roster_that_cannot
    roster_at(monkeypatch, url)

    async with running_app.app_context():
        with pytest.raises(raised):
            await directory.catch_up()

    assert carried == []
    cursor = await directory_service.get_roster_cursor(directory.CONSUMER)
    assert (cursor.applied_through, cursor.stopped_at) == (0, None)


async def test_the_listener_records_a_catch_up_the_roster_cannot_answer(
    running_app, with_ldap, carried, roster_that_cannot, monkeypatch
) -> None:
    """The listener's health says it, and the listener catches up again with a later payload."""
    from app import pubsub

    url, raised = roster_that_cannot
    roster_at(monkeypatch, url)
    server = config.PubSubConfig.model_validate({"url": "http://pubsub.example", "user": "user", "passwd": "password"})
    listener = pubsub.PubSubListener(directory.CONSUMER, server, "roster", None, directory.catch_up)

    async with running_app.app_context():
        await listener._run_catch_up()

    assert listener._missed_events is True, "caught up again later"
    error = listener.health.last_catch_up_error
    assert error is not None and error.startswith(f"{raised.__name__}: "), error
    assert listener.health.catch_ups_last_24h == 0
    assert carried == []


@pytest.fixture
def hourly(monkeypatch) -> list[str]:
    """The hourly task's other step, reading the roles again, recorded rather than run."""
    ran: list[str] = []

    async def refreshed() -> None:
        ran.append("roles")

    monkeypatch.setattr(roles, "refresh", refreshed)
    return ran


async def test_the_hourly_task_reads_the_roles_again_where_the_roster_cannot_answer_the_directory(
    running_app, with_ldap, carried, hourly, roster_that_cannot, monkeypatch, caplog
) -> None:
    """The directory's catch-up and the roles' reading run one after the other in the hourly task: the first
    failing does not take the second with it, and is logged rather than raised. A refusal is an error - nothing
    presents a credential, a deployment that should not be - and a roster that does not answer a warning."""
    from app import tasks

    url, raised = roster_that_cannot
    roster_at(monkeypatch, url)

    async with running_app.app_context():
        with caplog.at_level(logging.WARNING):
            await tasks.catch_up_and_read_the_roles_again()

    assert hourly == ["roles"]
    assert carried == []
    said = [record for record in caplog.records if "the directory could not catch up" in record.getMessage()]
    level = "ERROR" if raised is service_http.RefusedError else "WARNING"
    assert [(record.levelname, raised.__name__ in record.getMessage()) for record in said] == [(level, True)]


async def test_the_hourly_task_fails_on_anything_else_the_directory_raises(
    running_app, with_ldap, carried, hourly, monkeypatch
) -> None:
    """Only a roster that cannot answer or refuses is passed over: a defect fails the task, as it did."""
    from app import tasks

    async def broken(after: int = 0, limit: int = 0) -> list[Any]:
        raise RuntimeError("a defect")

    monkeypatch.setattr(roster_client, "changes", broken)

    async with running_app.app_context():
        with pytest.raises(RuntimeError, match="a defect"):
            await tasks.catch_up_and_read_the_roles_again()

    assert hourly == ["roles"], "read again all the same"


async def test_a_roster_that_answers_the_same_page_whatever_the_cursor_stops_the_catch_up(
    running_app, with_ldap, carried, monkeypatch
) -> None:
    """A page that does not start after the cursor is not the route's answer: carried out, it would apply the
    same changes over and over, each time moving the place back."""
    reads: list[str] = []

    async def same_page(request: web.Request) -> web.StreamResponse:
        reads.append(request.query_string)
        page = [_change(1, "first"), _change(2, "second")] if len(reads) <= 3 else []
        return web.json_response(page)

    other = web.Application()
    other.router.add_get("/api/roster/changes", same_page)
    server = TestServer(other, host="127.0.0.1")
    await server.start_server()
    try:
        roster_at(monkeypatch, f"http://127.0.0.1:{server.port}")
        async with running_app.app_context():
            with pytest.raises(service_http.UnavailableError, match="the roster answered what its route does not"):
                await directory.catch_up()
    finally:
        await server.close()

    assert carried == ["first", "second"]
    assert reads == ["after=0&limit=1000", "after=2&limit=1000"]
    assert (await directory_service.get_roster_cursor(directory.CONSUMER)).applied_through == 2


# --- carrying a change out: `record` ----------------------------------------------------------------


def _change(change_id: int, uid: str) -> dict[str, Any]:
    return {
        "id": change_id,
        "body_id": "arbustum",
        "body_kind": "pmc",
        "body_name": "Arbustum",
        "change": "committer-joined",
        "uid": uid,
        "detail": None,
        "source": "api",
        "by": "bt",
        "publication": None,
        "vote": None,
        "at": "2025-06-18T09:30:00Z",
    }


async def test_a_change_whose_record_the_roster_cannot_answer_stops_the_catch_up_at_it(
    running_app, with_ldap, roster_fake, monkeypatch
) -> None:
    """As any change that fails: its place and why are kept, and every later change waits behind it."""
    stand_in(monkeypatch, Server())
    for uid in ("first", "second"):
        roster_fake.change(
            body_id="arbustum", body_kind="pmc", body_name="Arbustum", change="committer-joined", uid=uid, source="api"
        )
    roster_fake.unavailable("record")

    async with running_app.app_context():
        await directory.catch_up()

    cursor = await directory_service.get_roster_cursor(directory.CONSUMER)
    assert (cursor.applied_through, cursor.stopped_at) == (0, 1)
    assert (cursor.detail or "").startswith("UnavailableError: "), cursor.detail


# --- the daily comparison: `record` and `podlings` ---------------------------------------------------


@pytest.fixture
def status(monkeypatch) -> None:
    """The comparison's answers as nothing has run yet, put back afterwards."""
    for name in ("last", "failed", "report", "report_failed"):
        monkeypatch.setattr(drift._STATUS, name, None)


async def test_a_comparison_the_roster_cannot_answer_says_so_and_is_raised(app, with_ldap, status, monkeypatch) -> None:
    roster_at(monkeypatch, nowhere())

    with pytest.raises(service_http.UnavailableError):
        await drift.compare()

    failed = drift.last_failure()
    assert failed is not None and failed.why.startswith("UnavailableError: "), failed


async def test_the_daily_check_warns_where_the_roster_does_not_answer(
    app, with_ldap, status, rereads, monkeypatch, caplog
) -> None:
    """The roster is down while it restarts: nothing is wrong that its next answer does not mend, and the status page
    says the comparison failed."""
    roster_at(monkeypatch, nowhere())

    with caplog.at_level(logging.WARNING, logger="app.directory"):
        await directory.check()

    logged = [record for record in caplog.records if record.name == "app.directory"]
    assert [record.levelno for record in logged] == [logging.WARNING]
    assert "LDAP was not compared with the roster, the roster did not answer" in logged[0].getMessage()
    assert logged[0].exc_info is None, "no traceback"
    failed = drift.last_failure()
    assert failed is not None and failed.why.startswith("UnavailableError: "), failed
    assert rereads == ["reread"], "it reads LDAP again first"


async def test_the_daily_check_still_fails_where_the_roster_refuses(
    running_app, with_ldap, status, rereads, roster_fake
) -> None:
    """A refusal is a configuration or a JWT that is wrong, not a roster that is down."""
    roster_fake.refuse()

    with pytest.raises(service_http.RefusedError):
        await directory.check()


async def test_the_daily_check_still_fails_where_ldap_cannot_be_read(
    app, with_ldap, status, rereads, monkeypatch
) -> None:
    """Only a roster that did not answer is a warning: LDAP that cannot be read is a fault of its own."""

    async def unreadable() -> dict[str, audit.Group]:
        raise bonsai.LDAPError("ldap.apache.org refused the bind")

    monkeypatch.setattr(audit, "read_owned", unreadable)
    monkeypatch.setattr(roster_client, "record", _no_bodies)

    with pytest.raises(bonsai.LDAPError):
        await directory.check()


async def _no_bodies() -> list[object]:
    return []


async def test_a_register_the_roster_cannot_answer_fails_the_check_within_ldap_alone(app, status, monkeypatch) -> None:
    roster_at(monkeypatch, nowhere())

    await drift._consistency({})

    failed = drift.last_report_failure()
    assert failed is not None and failed.why == "LookupError: the Incubator's podlings could not be read"


async def test_a_register_the_roster_refuses_fails_the_check_within_ldap_as_a_refusal(
    running_app, status, roster_fake, monkeypatch
) -> None:
    roster_fake.refuse()

    await drift._consistency({})

    failed = drift.last_report_failure()
    assert failed is not None and failed.why.startswith("RefusedError: "), failed


# --- settling a change made round the roster: `record` ----------------------------------------------


CHAIRS = audit.dn_of_service("pmc-chairs")


@pytest.fixture
def chairs(app, monkeypatch) -> Server:
    """LDAP holding cn=pmc-chairs as it is after somebody added sneaky to it round the roster."""
    server = ldap_at(monkeypatch, {})
    server.put(CHAIRS, objectClass=["groupOfNames"], cn=["pmc-chairs"], member=[person_dn("bt"), person_dn("sneaky")])
    return server


async def _unexpected() -> int:
    saved = DirectoryAudit(
        entry=audit.dn_of_service("pmc-chairs"),
        attribute="member",
        unexpected=True,
        change="added",
        value="sneaky",
        by="whimsy",
    )
    await directory_service.save_directory_audit([saved])
    [newest] = await directory_service.get_directory_audit(1)
    return newest.id or 0


async def test_the_secretary_puts_ldap_back_with_the_record_read_over_http(
    authenticated_client, roster_fake, secretary, chairs, record
) -> None:
    row_id = await _unexpected()

    undone = await (await authenticated_client("dle", roles="secretary")).post(f"/api/directory/audit/{row_id}/undo")

    assert undone.status_code == 200, await undone.get_data(as_text=True)
    assert chairs.writes == [f"modify {CHAIRS}: member +[] -['{person_dn('sneaky')}']"]
    assert chairs.entries[CHAIRS.lower()]["member"] == [person_dn("bt")]
    assert _asked(roster_fake, "record") == ["GET /api/roster/record?documents=true"]


async def test_an_undo_the_roster_cannot_answer_is_503_settles_nothing_and_touches_nothing(
    authenticated_client, secretary, chairs, monkeypatch, caplog
) -> None:
    row_id = await _unexpected()
    roster_at(monkeypatch, nowhere())
    signed_in = await authenticated_client("dle", roles="secretary")

    failed = await signed_in.post(f"/api/directory/audit/{row_id}/undo")

    assert failed.status_code == 503
    assert "the roster cannot be asked now: try again" in await failed.get_data(as_text=True)
    assert chairs.writes == []
    [still] = await (await signed_in.get("/api/directory/audit?unexpected=true")).get_json()
    assert (still["id"], still["settledHow"]) == (row_id, None)
    logged = [record.exc_info[1] for record in caplog.records if record.exc_info and record.exc_info[1]]
    assert [type(error.__cause__) for error in logged] == [service_http.UnavailableError], (
        "why, for whoever reads the log"
    )


async def test_an_undo_the_roster_refuses_is_500_settles_nothing_and_touches_nothing(
    authenticated_client, secretary, chairs, roster_fake
) -> None:
    """A refusal is not a roster that does not answer: try again would not help."""
    row_id = await _unexpected()
    signed_in = await authenticated_client("dle", roles="secretary")
    roster_fake.refuse()

    failed = await signed_in.post(f"/api/directory/audit/{row_id}/undo")

    assert failed.status_code == 500
    said = await failed.get_data(as_text=True)
    assert "nothing was settled, and LDAP was not touched" in said
    assert "the roster cannot be asked now" not in said
    assert chairs.writes == []


async def test_an_undo_whose_ldap_does_not_answer_is_not_the_roster_s_503(
    authenticated_client, secretary, chairs, record, monkeypatch
) -> None:
    """The roster answered; LDAP did not. The undo says so of LDAP, as it did before."""
    row_id = await _unexpected()

    def down(_entry: Any) -> None:
        raise bonsai.ConnectionError("ldap.apache.org did not answer")

    monkeypatch.setattr(chairs, "modify", down)
    failed = await (await authenticated_client("dle", roles="secretary")).post(f"/api/directory/audit/{row_id}/undo")

    assert failed.status_code == 503
    said = await failed.get_data(as_text=True)
    assert "LDAP could not be written" in said
    assert "the roster cannot be asked now" not in said


# --- an LDAP change event: `record` ------------------------------------------------------------------


async def test_an_ldap_event_the_roster_cannot_answer_for_reads_everything_again(
    app, with_ldap, rereads, monkeypatch, caplog
) -> None:
    roster_at(monkeypatch, nowhere())

    with caplog.at_level(logging.ERROR):
        await directory.on_ldap_event({"dn": audit.dn_of_service("pmc-chairs")})

    assert rereads == ["reread"]
    assert f"could not read {audit.dn_of_service('pmc-chairs')} again" in caplog.text
    assert "UnavailableError" in caplog.text


@pytest.fixture
def rereads(monkeypatch) -> list[str]:
    calls: list[str] = []

    async def reread() -> None:
        calls.append("reread")

    monkeypatch.setattr(directory, "reread", reread)
    return calls
