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
from typing import TYPE_CHECKING

from app import directory
from app.directory import drift, people
from app.directory import service as directory_service
from tests.fakes.cases import ACCOUNTS, holding, ldap_at

if TYPE_CHECKING:
    import pytest

AT = datetime.datetime(2025, 4, 1, 3, 45, tzinfo=datetime.UTC)


async def _page(authenticated_client) -> str:
    admin = await authenticated_client("zed", "admin")
    answer = await admin.get("/admin/server-status")
    assert answer.status_code == 200
    # the page as a reader reads it: one space wherever the template breaks a line
    return " ".join((await answer.get_data(as_text=True)).split())


async def test_a_new_directory_says_it_has_read_and_compared_nothing_yet(authenticated_client) -> None:
    page = await _page(authenticated_client)

    assert "None carried out yet." in page
    assert "It applies none of them: no LDAP configured." in page
    assert "Not read since the server started." in page
    assert "0 admins" in page and "0 Secretaries" in page
    assert "No pubsub configured" in page
    assert "Not compared with the roster since the server started" in page


async def test_the_page_says_how_far_the_directory_has_got_and_what_it_read(
    running_app, authenticated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    ldap_at(monkeypatch, ACCOUNTS)
    holding(monkeypatch, admins=("bob", "mia"), secretaries=("zed",))
    async with running_app.app_context():
        await people.refresh()
        cursor = directory_service.RosterCursor(
            consumer=directory.CONSUMER, applied_through=7, stopped_at=8, detail="could not add zed to cn=arbustum"
        )
        await directory_service.save_roster_cursor(cursor)
    monkeypatch.setattr(drift._STATUS, "last", drift.Drift(checked_at=AT, differences=["cn=arbustum: one"]))
    monkeypatch.setattr(drift._STATUS, "failed", drift.Failure(at=AT, why="LDAP said no to zed@example.net"))

    page = await _page(authenticated_client)

    assert "Carried out through change #7." in page
    assert "It stopped at #8, which every later change waits behind; the log says why." in page
    assert "Read 4 accounts at" in page
    assert "2 admins" in page and "1 Secretary, from the roster" in page
    assert "Compared with the roster at 2025-04-01 03:45:00 UTC: 1 difference." in page
    assert "The comparison at 2025-04-01 03:45:00 UTC failed; the log says why." in page
    # an admin keeps the instance running and reads nobody's data: not the failure's detail, a name or an address
    for personal in ("could not add zed", "zed@example.net", "Zoë Ångström", "bob@apache.org"):
        assert personal not in page, personal


async def test_each_listener_is_a_row_of_its_health(authenticated_client, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import pubsub

    monkeypatch.setattr(pubsub, "_HEALTH", {"directory: LDAP": pubsub.ListenerHealth()})

    page = await _page(authenticated_client)

    assert '<th scope="row">directory: LDAP</th> <td>not started</td>' in page
    assert "No pubsub configured" not in page
