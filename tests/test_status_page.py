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

"""The directory's own health on its server status page: its place in the roster's changes, what it read of LDAP
and of the roles, its pubsub listeners and the daily check - and nobody's name, address or failure detail."""

from __future__ import annotations

import datetime

import pytest

from app import directory, pubsub
from app.directory import consistency, drift, people, roles
from app.directory import service as directory_service
from tests.fakes.cases import ACCOUNTS, NOW, holding, ldap_at

AT = datetime.datetime(2025, 4, 1, 3, 45, tzinfo=datetime.UTC)


async def _page(authenticated_client) -> str:
    # a uid no fixture names: the frame shows the reader's own uid, and the page is checked for the others'
    admin = await authenticated_client("ops-admin", "admin")
    answer = await admin.get("/admin/server-status")
    assert answer.status_code == 200
    # the page as a reader reads it: one space wherever the template breaks a line
    return " ".join((await answer.get_data(as_text=True)).split())


@pytest.fixture(autouse=True)
def _nothing_read_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a server that has read nothing holds, whatever a test before this one read on this worker: each
    of these is module state that the directory's own tests fill and leave filled."""
    monkeypatch.setattr(roles, "_READ", roles._Read())
    monkeypatch.setattr(drift, "_STATUS", drift._Status())
    monkeypatch.setattr(people, "_CACHE", people._Cache())
    monkeypatch.setattr(pubsub, "_HEALTH", {})


async def test_a_new_directory_says_it_has_read_and_compared_nothing_yet(authenticated_client) -> None:
    page = await _page(authenticated_client)

    assert "None carried out yet." in page
    assert "It applies none of them: no LDAP configured." in page
    # nothing read is not nobody held: no count of either role before it is read
    assert "No LDAP configured: no account is known, and nobody holds the admin's role." in page
    assert "The Secretaries not read from the roster yet." in page
    assert "admins," not in page and "Secretaries, from" not in page
    assert "No pubsub configured" in page
    assert "Not compared with the roster since the server started" in page


async def test_with_ldap_and_nothing_read_the_page_says_so(authenticated_client, monkeypatch) -> None:
    ldap_at(monkeypatch, ACCOUNTS)

    page = await _page(authenticated_client)

    assert "LDAP not read since the server started." in page
    assert "The admins not read yet." in page


async def test_the_page_says_how_far_the_directory_has_got_and_what_it_read(
    running_app, authenticated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    ldap_at(monkeypatch, ACCOUNTS)
    holding(monkeypatch, admins=("bob", "mia"), secretaries=("zed",))
    async with running_app.app_context():
        await people.refresh()
    monkeypatch.setattr(people._CACHE, "read_at", AT)
    async with running_app.app_context():
        cursor = directory_service.RosterCursor(
            consumer=directory.CONSUMER, applied_through=7, stopped_at=8, detail="could not add zed to cn=arbustum"
        )
        await directory_service.save_roster_cursor(cursor)
    monkeypatch.setattr(drift._STATUS, "last", drift.Drift(checked_at=AT, differences=["cn=arbustum: one"]))
    monkeypatch.setattr(drift._STATUS, "failed", drift.Failure(at=AT, why="LDAP said no to zed@example.net"))
    report = consistency.Report(
        checked_at=AT,
        no_body=[],
        outside=[],
        not_committers=["amy"],
        no_account=[],
        role_group=True,
        role_only=[],
        unix_only=[],
        closed=[],
        closed_count=0,
    )
    monkeypatch.setattr(drift._STATUS, "report", report)
    monkeypatch.setattr(drift._STATUS, "report_failed", drift.Failure(at=NOW, why="no such group as amy@example.org"))

    page = await _page(authenticated_client)

    assert "Carried out through change #7." in page
    assert "It stopped at #8, which every later change waits behind; the log says why." in page
    assert "4 accounts known; LDAP last read in full at 2025-04-01 03:45:00 UTC." in page
    assert (
        "2 admins, from <code>cn=infrastructure-root</code> and <code>cn=tooling</code>, read at 2025-04-01 12:00:00 UTC."
        in page
    )
    assert "1 Secretary, from the roster, read at 2025-04-01 12:00:00 UTC." in page
    assert "It applies none of them" not in page
    assert "Compared with the roster at 2025-04-01 03:45:00 UTC: 1 difference." in page
    assert "The comparison at 2025-04-01 03:45:00 UTC failed; the log says why." in page
    assert "Checked within LDAP at 2025-04-01 03:45:00 UTC." in page
    assert "The check within LDAP at 2025-04-01 12:00:00 UTC failed; the log says why." in page
    # an admin keeps the instance running and reads nobody's data: not the failure's detail, a name or an address
    for personal in ("could not add zed", "zed@example.net", "amy@example.org", "Zoë Ångström", "bob@apache.org"):
        assert personal not in page, personal


async def test_each_listener_is_a_row_of_its_health(authenticated_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pubsub, "_HEALTH", {"directory: LDAP": pubsub.ListenerHealth()})

    page = await _page(authenticated_client)

    assert '<th scope="row">directory: LDAP</th> <td>not started</td>' in page
    assert "<td>none</td>" in page
    assert "No pubsub configured" not in page


async def test_a_listener_says_it_failed_and_not_what_its_error_names(
    authenticated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pubsub, "_now", lambda: AT)
    health = pubsub.ListenerHealth()
    health.arrived()
    health.catch_up_failed("no account for amy@example.org")
    health.disconnected("IntegrityError: [parameters: ('could not add zed to cn=arbustum',)]")
    monkeypatch.setattr(pubsub, "_HEALTH", {"directory: roster": health})

    page = await _page(authenticated_client)

    assert '<th scope="col">Last heard</th>' in page and "<td>2025-04-01 03:45:00 UTC</td>" in page
    assert "<td>reconnecting</td>" in page and "<td>in the log</td>" in page
    for personal in ("zed", "amy@example.org", "IntegrityError"):
        assert personal not in page, personal


async def test_the_recent_events_say_the_topic_and_the_outcome_and_nothing_of_the_payload(
    authenticated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pubsub, "_now", lambda: AT)
    health = pubsub.ListenerHealth()
    health.heard("an event on roster")
    health.caught_up(0.25)
    health.heard("an event on ldap")
    health.handling_failed()
    monkeypatch.setattr(pubsub, "_HEALTH", {"directory": health})

    page = await _page(authenticated_client)

    assert 'data-testid="recent-events"' in page
    assert "<td>an event on roster</td>" in page and "<td>caught up in 0.25 s</td>" in page
    assert "<td>an event on ldap</td>" in page and "<td>failed: the log says why</td>" in page


async def test_a_listener_that_heard_nothing_says_so(authenticated_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pubsub, "_HEALTH", {"directory": pubsub.ListenerHealth()})

    page = await _page(authenticated_client)

    assert "No event heard since the server started, besides the keepalives." in page


async def test_the_recent_events_of_every_listener_are_listed_the_newest_first(
    authenticated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    times = iter(AT + datetime.timedelta(minutes=minute) for minute in (0, 1, 2))
    monkeypatch.setattr(pubsub, "_now", lambda: next(times))
    roster, ldap = pubsub.ListenerHealth(), pubsub.ListenerHealth()
    roster.heard("first")
    ldap.heard("second")
    roster.heard("third")
    monkeypatch.setattr(pubsub, "_HEALTH", {"directory": roster, "directory: LDAP": ldap})

    page = await _page(authenticated_client)

    assert page.index("<td>third</td>") < page.index("<td>second</td>") < page.index("<td>first</td>")
