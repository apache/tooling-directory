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
its directors and admins from them, and the roster on its own, which reads its admins from them
(apache/tooling-agenda#1282) - each by the JWT it signs. A session is refused."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from asfauthz.service_identity import DIRECTORY, ROSTER, KeyRing, sign, tokens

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


async def test_the_roster_s_jwt_is_let_in(running_app, monkeypatch, tmp_path: pathlib.Path) -> None:
    """Past the guard: what the route answers then - 503 here, where there is no LDAP - is not a refusal."""
    ring = KeyRing(tmp_path / "roster-keys", ROSTER)
    async with _keys_of(ring) as url:
        monkeypatch.setattr(config.get().roster, "url", url)
        answer = await running_app.test_client().get(PATH, headers={"Authorization": f"Bearer {sign(ring, DIRECTORY)}"})

    assert answer.status_code not in (401, 403), await answer.get_data(as_text=True)


async def test_the_bat_core_s_jwt_is_let_in(running_app, bat) -> None:
    answer = await running_app.test_client().get(PATH, headers={"Authorization": bat.bearer()})

    assert answer.status_code not in (401, 403), await answer.get_data(as_text=True)


@pytest.mark.parametrize("roles", ["admin", "secretary"])
async def test_a_session_is_refused(authenticated_client, roles: str) -> None:
    signed_in = await authenticated_client("bob", roles)

    assert (await signed_in.get(PATH)).status_code in (401, 403)
