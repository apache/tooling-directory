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

"""Who may ask for the members of a service group (`GET /api/directory/groups/<cn>/members`): BAT core, which seats
its directors and admins from them, and the roster on its own and Secretary records, which read their admins from
them (apache/tooling-agenda#1282) - each by the JWT it signs. A session is refused."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from asfauthz.service_identity import DIRECTORY, ROSTER, SECRETARY_RECORDS, KeyRing, sign, tokens

from app import config

if TYPE_CHECKING:
    import pathlib
    from collections.abc import AsyncIterator

PATH = "/api/directory/groups/tooling/members"


@contextlib.asynccontextmanager
async def _keys_of(ring: KeyRing) -> AsyncIterator[str]:
    """A service's keys, published on loopback where the directory reads them."""

    async def keys(_request: web.Request) -> web.Response:
        return web.json_response(tokens.jwks(ring))

    app = web.Application()
    app.router.add_get(tokens.JWKS_PATH, keys)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://127.0.0.1:{server.port}"
    finally:
        await server.close()


async def _asked_as_the_roster(running_app, monkeypatch, tmp_path: pathlib.Path, path: str, *, forged: bool = False):
    """`path` asked with a JWT that says the roster, its keys published at `roster.url` - and, `forged`, signed with
    a key of somebody else's that says the roster too."""
    published = KeyRing(tmp_path / "roster-keys", ROSTER)
    signing = KeyRing(tmp_path / "forged-keys", ROSTER) if forged else published
    async with _keys_of(published) as url:
        monkeypatch.setattr(config.get().roster, "url", url)
        return await running_app.test_client().get(
            path, headers={"Authorization": f"Bearer {sign(signing, DIRECTORY)}"}
        )


@pytest.mark.parametrize("group", ["infrastructure-root", "tooling"])
async def test_the_roster_s_jwt_is_let_in_for_the_admins(running_app, monkeypatch, tmp_path, group: str) -> None:
    """Past the guard to what the route answers: 503 here, where there is no LDAP."""
    answer = await _asked_as_the_roster(running_app, monkeypatch, tmp_path, f"/api/directory/groups/{group}/members")

    assert answer.status_code == 503
    assert "no LDAP is configured" in await answer.get_data(as_text=True)


async def test_the_roster_is_refused_the_board(running_app, monkeypatch, tmp_path) -> None:
    """It reads its admins alone: who sits on the board is BAT core's to ask."""
    answer = await _asked_as_the_roster(running_app, monkeypatch, tmp_path, "/api/directory/groups/board/members")

    assert answer.status_code == 403
    assert "the roster reads its admins alone" in await answer.get_data(as_text=True)


async def test_a_jwt_that_says_roster_and_is_not_signed_with_its_keys_is_refused(
    running_app, monkeypatch, tmp_path
) -> None:
    """What is checked is the signature, against the keys at `roster.url`, not the name the token gives."""
    answer = await _asked_as_the_roster(running_app, monkeypatch, tmp_path, PATH, forged=True)

    assert answer.status_code == 401


async def _asked_as_secretary_records(
    running_app, monkeypatch, tmp_path: pathlib.Path, path: str, *, forged: bool = False
):
    """`path` asked with a JWT that says Secretary records, its keys published at `secretary_records.url`."""
    published = KeyRing(tmp_path / "secretary-keys", SECRETARY_RECORDS)
    signing = KeyRing(tmp_path / "forged-keys", SECRETARY_RECORDS) if forged else published
    async with _keys_of(published) as url:
        monkeypatch.setattr(config.get(), "secretary_records", config.ServiceConfig(url=url))
        return await running_app.test_client().get(
            path, headers={"Authorization": f"Bearer {sign(signing, DIRECTORY)}"}
        )


@pytest.mark.parametrize("group", ["infrastructure-root", "tooling"])
async def test_secretary_records_jwt_is_let_in_for_the_admins(running_app, monkeypatch, tmp_path, group: str) -> None:
    """Past the guard to what the route answers: 503 here, where there is no LDAP."""
    answer = await _asked_as_secretary_records(
        running_app, monkeypatch, tmp_path, f"/api/directory/groups/{group}/members"
    )

    assert answer.status_code == 503
    assert "no LDAP is configured" in await answer.get_data(as_text=True)


async def test_secretary_records_is_refused_the_board(running_app, monkeypatch, tmp_path) -> None:
    """It reads its admins alone, as the roster does."""
    answer = await _asked_as_secretary_records(
        running_app, monkeypatch, tmp_path, "/api/directory/groups/board/members"
    )

    assert answer.status_code == 403
    assert "Secretary records reads its admins alone" in await answer.get_data(as_text=True)


async def test_a_jwt_that_says_secretary_records_and_is_not_signed_with_its_keys_is_refused(
    running_app, monkeypatch, tmp_path
) -> None:
    answer = await _asked_as_secretary_records(running_app, monkeypatch, tmp_path, PATH, forged=True)

    assert answer.status_code == 401


async def test_secretary_records_is_not_let_in_where_the_directory_knows_no_url_for_it(
    running_app, monkeypatch, tmp_path: pathlib.Path
) -> None:
    """Its keys are read at `secretary_records.url`: without one nothing proves who asks, so it is 401."""
    ring = KeyRing(tmp_path / "secretary-keys", SECRETARY_RECORDS)
    monkeypatch.setattr(config.get(), "secretary_records", None)

    answer = await running_app.test_client().get(PATH, headers={"Authorization": f"Bearer {sign(ring, DIRECTORY)}"})

    assert answer.status_code == 401


async def test_bat_core_s_jwt_is_let_in(running_app, bat) -> None:
    answer = await running_app.test_client().get(
        "/api/directory/groups/board/members", headers={"Authorization": bat.bearer()}
    )

    assert answer.status_code == 503
    assert "no LDAP is configured" in await answer.get_data(as_text=True)


@pytest.mark.parametrize("roles", ["admin", "secretary"])
async def test_a_session_is_refused(authenticated_client, roles: str) -> None:
    signed_in = await authenticated_client("bob", roles)

    assert (await signed_in.get(PATH)).status_code in (401, 403)
