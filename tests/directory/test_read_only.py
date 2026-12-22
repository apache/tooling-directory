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

"""The read-only switch (`app.read_only`): both ways of turning it on, a write refused before it starts, the jobs that
write held back, and the changes that waited carried out once the directory is writable again.

Each refusal is shown beside the same thing let through while the directory is writable, so that an assertion that
nothing happened cannot pass because nothing would have happened anyway."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from app import config, directory, read_only, tasks
from app.directory import audit, public, write
from app.directory import service as directory_service
from app.directory.tables import DirectoryAudit
from app.roster import client as roster_client

if TYPE_CHECKING:
    import pathlib

REASON = "Copying the directory's database to a new host; back at 14:00 UTC."


def _banner_from(monkeypatch: pytest.MonkeyPatch, banner: read_only.Banner | None = None) -> None:
    """The banner read from nowhere: for the tests that do not start the app, and so have no database."""

    async def source() -> read_only.Banner:
        return banner or read_only.Banner()

    monkeypatch.setattr(read_only, "_SOURCE", [source])


def _flag_file(text: str = REASON) -> pathlib.Path:
    path = read_only.flag_file()
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _no_flag_file(app):
    """No file left by a test before this one: the state directory is the suite's."""
    yield
    read_only.flag_file().unlink(missing_ok=True)


# --- the two switches ---------------------------------------------------------------------------------------


async def test_the_directory_is_writable_with_neither_switch(app, monkeypatch) -> None:
    _banner_from(monkeypatch)

    async with app.app_context():
        assert await read_only.state() == read_only.State(read_only=False, message="", by_file=False, by_banner=False)


async def test_the_file_makes_it_read_only_and_its_text_is_the_reason(app, monkeypatch) -> None:
    _banner_from(monkeypatch)
    async with app.app_context():
        _flag_file()
        assert await read_only.refusal() == REASON
        _flag_file("\n")
        assert await read_only.refusal() == read_only.DEFAULT_REASON
        read_only.flag_file().unlink()
        assert await read_only.refusal() is None


async def test_the_banner_alone_makes_it_read_only_and_a_notice_does_not(app, monkeypatch) -> None:
    async with app.app_context():
        _banner_from(monkeypatch, read_only.Banner(REASON, read_only=True))
        assert (await read_only.state()).by_banner
        assert await read_only.refusal() == REASON
        _banner_from(monkeypatch, read_only.Banner("LDAP maintenance on Friday.", read_only=False))
        assert await read_only.refusal() is None


async def test_a_banner_that_cannot_be_read_refuses_rather_than_lets_a_write_through(app, monkeypatch) -> None:
    async def broken() -> read_only.Banner:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(read_only, "_SOURCE", [broken])

    async with app.app_context():
        with pytest.raises(RuntimeError):
            await read_only.refusal()


# --- the admin page -----------------------------------------------------------------------------------------


async def _admin(authenticated_client):
    client = await authenticated_client("ops-admin", "admin")
    assert (await client.get("/admin/banner")).status_code == 200
    return client


async def _set(client, message: str, read_only_on: bool, action: str = "save"):
    form = {"message": message, "action": action}
    if read_only_on:
        form["readonly"] = "on"
    return await client.post("/admin/banner", form=form)


async def test_an_admin_makes_it_read_only_and_writable_again_without_a_deployment(
    running_app, authenticated_client
) -> None:
    admin = await _admin(authenticated_client)

    assert (await _set(admin, REASON, read_only_on=True)).status_code == 302
    async with running_app.app_context():
        assert await read_only.refusal() == REASON
        assert (await directory_service.get_system_banner()).set_by == "ops-admin"

    # the switch is a POST, and is let through while read-only
    assert (await _set(admin, "", read_only_on=False, action="clear")).status_code == 302
    async with running_app.app_context():
        assert await read_only.refusal() is None


async def test_the_newest_banner_wins_and_earlier_messages_are_offered_again(running_app, authenticated_client) -> None:
    admin = await _admin(authenticated_client)
    for message in ("first", "second", "first"):
        await _set(admin, message, read_only_on=False)
    await _set(admin, "", read_only_on=False, action="clear")

    async with running_app.app_context():
        assert (await directory_service.get_system_banner()).message == ""
        history = await directory_service.get_system_banner_history()
    assert [row.message for row in history] == ["first", "second"]
    page = await (await admin.get(f"/admin/banner?reuse={history[1].id}")).get_data(as_text=True)
    assert ">second</textarea>" in page
    for reuse in ("-1", "0", "99999999999999999999999"):
        assert (await admin.get(f"/admin/banner?reuse={reuse}")).status_code == 200, reuse


async def test_only_an_admin_sets_the_banner(running_app, authenticated_client) -> None:
    secretary = await authenticated_client("sec-only", "secretary")

    assert (await _set(secretary, REASON, read_only_on=True)).status_code == 403
    async with running_app.app_context():
        assert await directory_service.get_system_banner() is None


async def test_the_banner_is_on_every_page_and_the_status_page_says_why(running_app, authenticated_client) -> None:
    admin = await _admin(authenticated_client)
    await _set(admin, REASON, read_only_on=True)

    page = await (await admin.get("/")).get_data(as_text=True)
    status = await (await admin.get("/admin/server-status")).get_data(as_text=True)

    assert 'id="site-banner"' in page and "alert-warning" in page and "Read-only." in page
    assert REASON.replace("'", "&#39;") in page
    assert "yes, by the banner" in status


async def test_a_notice_is_on_every_page_without_read_only(running_app, authenticated_client) -> None:
    admin = await _admin(authenticated_client)
    await _set(admin, "LDAP maintenance on Friday.", read_only_on=False)

    page = await (await admin.get("/")).get_data(as_text=True)

    assert "alert-info" in page and "LDAP maintenance on Friday." in page and "Read-only." not in page


async def test_the_data_browser_shows_the_banners(running_app, authenticated_client) -> None:
    admin = await _admin(authenticated_client)
    await _set(admin, REASON, read_only_on=False)

    page = await (await admin.get("/admin/data/systembanner")).get_data(as_text=True)

    assert "Copying the directory" in page


async def test_making_it_writable_catches_up_at_once(running_app, authenticated_client, monkeypatch) -> None:
    caught_up = asyncio.Event()

    async def catch_up() -> str | None:
        caught_up.set()
        return None

    monkeypatch.setattr(directory, "catch_up", catch_up)
    admin = await _admin(authenticated_client)
    await _set(admin, REASON, read_only_on=True)
    assert not caught_up.is_set(), "made read-only, it catches up on nothing"

    await _set(admin, "", read_only_on=False, action="clear")

    await asyncio.wait_for(caught_up.wait(), 5)


# --- requests -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("switch", ["file", "banner"])
async def test_a_write_is_refused_with_the_reason_and_reads_go_on(
    running_app, authenticated_client, bat, monkeypatch, switch
) -> None:
    reread: list[bool] = []

    async def reading() -> None:
        reread.append(True)

    monkeypatch.setattr(directory, "reread", reading)
    client = running_app.test_client()

    async def refresh():
        return await client.post("/api/directory/refresh", headers={"Authorization": bat.bearer()})

    assert (await refresh()).status_code == 200, "writable, the reading runs"
    assert reread == [True]

    if switch == "file":
        async with running_app.app_context():
            _flag_file()
    else:
        await _set(await _admin(authenticated_client), REASON, read_only_on=True)
    refused = await refresh()

    assert refused.status_code == 503
    assert await refused.get_data(as_text=True) == REASON + "\n"
    assert reread == [True], "the reading did not start"
    status = await client.get("/api/directory/status", headers={"Authorization": bat.bearer()})
    assert status.status_code == 200, "a read goes on"


LET_THROUGH: list[str] = ["client.admin.set_banner"]
"""The routes past the refusal while the directory is read-only: the switch itself. Listed, so that one is not added
unseen."""


def test_the_routes_let_through_while_read_only_are_these_and_no_others(app) -> None:
    let_through = sorted(
        endpoint for endpoint, view in app.view_functions.items() if getattr(view, "let_through", False)
    )

    assert let_through == LET_THROUGH


# --- what writes without a request --------------------------------------------------------------------------


@pytest.fixture
async def configured(running_app, monkeypatch):
    """A directory with LDAP configured, out of dev mode, so that a catch-up would write."""
    monkeypatch.setattr(
        config.get(), "ldap", config.LDAPConfig(uri="ldap://example.invalid", binddn="cn=test", bindpw="")
    )
    monkeypatch.setattr(config.get().base, "dev_mode", False)
    async with running_app.app_context():
        yield


async def test_a_catch_up_waits_while_read_only_and_carries_out_what_waited_after(
    configured, roster_fake, monkeypatch
) -> None:
    carried: list[int] = []

    async def carry_out(change: roster_client.Change) -> None:
        carried.append(change.id)

    monkeypatch.setattr(write, "carry_out", carry_out)
    change = roster_fake.change(
        body_id="arbustum", body_kind="pmc", body_name="Arbustum", change="committer-joined", uid="first"
    )["id"]
    _flag_file()

    assert await directory.catch_up() == f"the directory is read-only: {REASON}"
    assert carried == []
    assert (await directory_service.get_roster_cursor(directory.CONSUMER)).applied_through == 0

    read_only.flag_file().unlink()
    assert await directory.catch_up() is None
    assert carried == [change]


async def test_ldap_takes_no_write_while_read_only(configured) -> None:
    """The backstop under every gate: a change that reached `carry_out` all the same."""
    _flag_file()
    change = roster_client.Change(
        id=1,
        body_id="arbustum",
        body_kind="pmc",
        body_name="Arbustum",
        change="committer-joined",
        uid="first",
        detail=None,
        source=None,
        by=None,
        publication=None,
        vote=None,
        at="2025-04-01T12:00:00Z",  # type: ignore[arg-type]
    )

    with pytest.raises(read_only.ReadOnlyError, match="Copying the directory"):
        await write.carry_out(change)


async def test_the_public_files_are_built_only_while_writable(configured, monkeypatch) -> None:
    built: list[bool] = []

    async def build() -> None:
        built.append(True)

    async def compare() -> None:
        return None

    monkeypatch.setattr(public, "build", build)
    monkeypatch.setattr(tasks.comparison, "compare", compare)
    _flag_file()
    await tasks.build_the_public_files()
    assert built == []

    read_only.flag_file().unlink()
    await tasks.build_the_public_files()
    assert built == [True]


async def test_the_audit_holds_what_it_finds_while_read_only_and_writes_it_after(configured, monkeypatch) -> None:
    """The last reading of each group moves on with each reading, so a change not written then would be lost."""
    monkeypatch.setattr(audit, "_HELD", [])
    found = DirectoryAudit(entry="cn=board,ou=groups,ou=services,dc=apache,dc=org", attribute="member", change="added")
    _flag_file()

    await audit._save([found])
    assert await directory_service.get_directory_audit(10) == []

    read_only.flag_file().unlink()
    await audit._save([])
    assert [(row.entry, row.change) for row in await directory_service.get_directory_audit(10)] == [
        ("cn=board,ou=groups,ou=services,dc=apache,dc=org", "added")
    ]
