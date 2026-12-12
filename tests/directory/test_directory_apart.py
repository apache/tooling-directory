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

"""The directory in a process of its own, as it is deployed (`tests.directory.apart`), asked over HTTP from this
one: BAT core's keys and the roster's fake on loopback here (`tests.fakes.serving.BatCore`, `tests.fakes.roster`).
The directory checks BAT core's JWT against the keys at `agenda.url`, and signs its own to the roster, which a
test checks against the keys the directory publishes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import sys
import time
from typing import TYPE_CHECKING

import aiohttp
import jwt
import pytest
import yaml
from asfauthz.service_identity import DIRECTORY, ROSTER, keys

from tests.fakes.serving import nowhere

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from tests.fakes.roster import RosterFake
    from tests.fakes.serving import BatCore

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent


@pytest.fixture
async def apart(tmp_path: pathlib.Path, bat: BatCore, roster_fake: RosterFake) -> AsyncIterator[str]:
    """The directory in a process of its own, at a url on loopback; the roster listing zed as the Secretary."""
    roster_fake.lists({"id": "secretary", "kind": "executive-office", "name": "Secretary", "holder": "zed"})
    (tmp_path / "state").mkdir()
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "base": {"state_dir": str(tmp_path / "state")},
                "logging": {"file": None},
                "agenda": {"url": bat.url},
                "roster": {"url": roster_fake.url},
                "ldap": {"uri": "ldap://directory.invalid", "binddn": "cn=bat,dc=apache,dc=org", "bindpw": ""},
            }
        )
    )
    url = nowhere()
    port = int(url.rpartition(":")[2])
    log = (tmp_path / "directory.log").open("w")
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "tests.directory.apart", str(tmp_path), str(port), cwd=ROOT, stdout=log, stderr=log
    )
    try:
        await _until_it_answers(f"{url}/test/ready", process, tmp_path / "directory.log")
        yield url
    finally:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            process.kill()
        log.close()


async def _until_it_answers(url: str, process: asyncio.subprocess.Process, log: pathlib.Path) -> None:
    deadline = time.monotonic() + 60
    async with aiohttp.ClientSession() as session:
        while time.monotonic() < deadline:
            if process.returncode is not None:
                raise AssertionError(f"the directory stopped: {log.read_text()[-3000:]}")
            with contextlib.suppress(aiohttp.ClientError):
                async with session.get(url) as answer:
                    if answer.status == 200:
                        return
            await asyncio.sleep(0.2)
    raise AssertionError(f"the directory did not answer in 60 seconds: {log.read_text()[-3000:]}")


async def _get(url: str, authorization: str | None = None) -> tuple[int, str, str]:
    headers = {} if authorization is None else {"Authorization": authorization}
    async with aiohttp.ClientSession() as session, session.get(url, headers=headers) as answer:
        return answer.status, answer.content_type, await answer.text()


async def test_the_directory_publishes_its_own_keys_and_no_other(apart: str) -> None:
    status, _, published = await _get(f"{apart}/.well-known/jwks.json")

    assert status == 200
    assert {keys.identity_of(key["kid"]) for key in json.loads(published)["keys"]} == {DIRECTORY}


async def test_bat_asks_the_directory_for_its_accounts_with_its_jwt(apart: str, bat: BatCore) -> None:
    """Let in by BAT core's JWT, checked against the keys at `agenda.url`."""
    status, _, people = await _get(f"{apart}/api/directory/people", bat.bearer())

    assert status == 200, people
    assert sorted(person["uid"] for person in json.loads(people)) == ["amy", "bob", "mia", "zed"]


async def test_a_route_for_services_alone_lets_bat_in_by_its_jwt(apart: str, bat: BatCore) -> None:
    status, _, members = await _get(f"{apart}/api/directory/groups/board/members", bat.bearer())

    assert (status, json.loads(members)) == (200, ["zed", "amy"])


async def test_the_directory_refuses_a_request_with_neither_session_nor_jwt(apart: str) -> None:
    status, _, _ = await _get(f"{apart}/api/directory/groups/board/members")

    assert status in (401, 403)


async def test_the_directory_answers_a_path_it_has_no_route_for_as_plain_text(apart: str) -> None:
    """Behind the guard, as the `API` blueprint answers an error (`asfauthz.quart.api`), and not Werkzeug's HTML:
    a client puts what it was answered into the error it raises."""
    async with aiohttp.ClientSession() as session, session.post(f"{apart}/api/no-such-route") as answer:
        assert (answer.status, answer.content_type) == (403, "text/plain")


async def test_the_directory_reads_its_roles_from_ldap_and_the_roster_with_a_jwt_it_publishes_the_key_of(
    apart: str, roster_fake: RosterFake
) -> None:
    """ADMIN from `cn=infrastructure-root` and `cn=tooling`, SECRETARY from the roster's current bodies, asked with a
    JWT made for the roster and signed with a key the directory publishes."""
    held = {uid: json.loads((await _get(f"{apart}/test/roles/{uid}"))[2]) for uid in ("bob", "mia", "zed", "amy")}
    presented = roster_fake.presented[roster_fake.reached.index("bodies")]
    _, _, published = await _get(f"{apart}/.well-known/jwks.json")

    assert held == {"bob": ["ADMIN"], "mia": ["ADMIN"], "zed": ["SECRETARY"], "amy": []}
    assert presented is not None and presented.startswith("Bearer ")
    token = presented.removeprefix("Bearer ")
    signing = jwt.PyJWKSet.from_dict(json.loads(published))[jwt.get_unverified_header(token)["kid"]]
    assert jwt.decode(token, signing.key, algorithms=["EdDSA"], audience=ROSTER)["iss"] == DIRECTORY
