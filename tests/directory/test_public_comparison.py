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

"""The public files against Whimsy's copies (`app.directory.comparison`): where they differ, since when, and since
when they agree - and never what either holds."""

from __future__ import annotations

import contextlib
import datetime
import json
from typing import TYPE_CHECKING, Any

import pydantic
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from app import config
from app.directory import comparison, public
from app.directory import service as directory_service

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

NOW = datetime.datetime(2026, 12, 14, 12, 0, tzinfo=datetime.UTC)
GROUPS = {"lastTimestamp": "20250101000000Z", "group_count": 1, "groups": {"member": {"roster": ["amy", "zed"]}}}
PEOPLE = {"people_count": 1, "people": {"amy": {"name": "Amy Public", "createTimestamp": "20030418104123Z"}}}


def test_equal_files_have_no_difference_whatever_the_order_of_keys() -> None:
    assert list(comparison.differences({"a": 1, "b": [1, 2]}, {"b": [1, 2], "a": 1})) == []


def test_a_difference_is_where_it_is_and_never_what_it_is() -> None:
    ours = {"people": {"amy": {"name": "Amy Cn", "noLogin": True}, "bob": {}}, "people_count": 2}
    theirs = {"people": {"amy": {"name": "Amy Public"}, "zed": {}}, "people_count": 2}

    found = list(comparison.differences(ours, theirs))

    assert found == [
        "people/amy/name",
        f"people/amy/noLogin ({comparison.ONLY_HERE})",
        f"people/bob ({comparison.ONLY_HERE})",
        f"people/zed ({comparison.ONLY_THERE})",
    ]
    assert not any("Amy" in path for path in found)


def test_a_list_differs_whole_and_a_number_is_not_a_boolean() -> None:
    assert list(comparison.differences({"r": ["a", "b"]}, {"r": ["b", "a"]})) == ["r"]
    assert list(comparison.differences({"pmc": 1}, {"pmc": True})) == ["pmc"]
    assert list(comparison.differences([], {})) == ["(the whole file)"]


@contextlib.asynccontextmanager
async def _whimsy(files: dict[str, Any]) -> AsyncIterator[str]:
    """Whimsy on loopback, serving `files` at /public/; any other is 404."""

    async def served(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name not in files:
            raise web.HTTPNotFound
        return web.json_response(files[name])

    app = web.Application()
    app.router.add_get("/public/{name}", served)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://127.0.0.1:{server.port}"
    finally:
        await server.close()


@pytest.fixture(autouse=True)
def forgotten():
    public.forget()
    yield
    public.forget()


def _ours(monkeypatch, name: str, content: dict[str, Any]) -> None:
    monkeypatch.setitem(public._PUBLISHED, name, public.Published(public.as_published(content), NOW))


@pytest.fixture
async def whimsy(running_app, monkeypatch) -> AsyncIterator[dict[str, Any]]:
    """Whimsy serving what a test puts in, where the app compares with it; the directory's groups and people files
    built."""
    files: dict[str, Any] = {}
    async with _whimsy(files) as url:
        monkeypatch.setattr(config.get(), "whimsy", config.WhimsyConfig(url=url))
        _ours(monkeypatch, public.GROUPS, GROUPS)
        _ours(monkeypatch, public.PEOPLE, PEOPLE)
        yield files


async def _rows() -> dict[str, Any]:
    return dict(await directory_service.get_public_comparisons())


async def test_a_file_that_is_the_same_agrees_from_the_first_comparison(whimsy) -> None:
    whimsy[public.GROUPS] = GROUPS

    await comparison.compare(NOW)

    row = (await _rows())[public.GROUPS]
    assert (row.failed, row.seen, row.agrees_since) == (None, {}, NOW)


async def test_a_difference_counts_once_it_has_lasted_and_ends_the_agreement(whimsy) -> None:
    whimsy[public.PEOPLE] = PEOPLE
    await comparison.compare(NOW)
    whimsy[public.PEOPLE] = {**PEOPLE, "people": {"amy": {**PEOPLE["people"]["amy"], "name": "Amy Else"}}}

    await comparison.compare(NOW + datetime.timedelta(minutes=15))
    early = (await _rows())[public.PEOPLE]
    later = NOW + datetime.timedelta(minutes=15) + comparison.LASTING
    await comparison.compare(later)
    late = (await _rows())[public.PEOPLE]

    # seen, but not lasting yet: the file still agrees
    assert (list(early.seen), early.agrees_since) == (["people/amy/name"], NOW)
    assert comparison.lasting(early, NOW + datetime.timedelta(minutes=15)) == []
    # lasted: it no longer agrees, and the place is kept with when it was first seen
    assert late.agrees_since is None
    assert comparison.lasting(late, later) == ["people/amy/name"]
    assert late.seen["people/amy/name"] == (NOW + datetime.timedelta(minutes=15)).isoformat()


async def test_a_difference_gone_before_it_lasted_leaves_the_agreement_as_it_was(whimsy) -> None:
    whimsy[public.GROUPS] = {**GROUPS, "group_count": 2}
    await comparison.compare(NOW)
    whimsy[public.GROUPS] = GROUPS

    await comparison.compare(NOW + datetime.timedelta(minutes=30))

    row = (await _rows())[public.GROUPS]
    assert (row.seen, row.agrees_since) == ({}, NOW)


async def test_agreement_starts_again_once_a_lasting_difference_is_gone(whimsy) -> None:
    whimsy[public.GROUPS] = {**GROUPS, "group_count": 2}
    await comparison.compare(NOW)
    await comparison.compare(NOW + comparison.LASTING)
    whimsy[public.GROUPS] = GROUPS
    again = NOW + comparison.LASTING + datetime.timedelta(minutes=15)

    await comparison.compare(again)

    assert (await _rows())[public.GROUPS].agrees_since == again


async def test_a_file_not_built_or_not_had_from_whimsy_is_not_compared_and_keeps_what_was_found(whimsy) -> None:
    whimsy[public.PEOPLE] = {**PEOPLE, "people_count": 2}
    await comparison.compare(NOW)
    del whimsy[public.PEOPLE]

    await comparison.compare(NOW + datetime.timedelta(minutes=15))

    rows = await _rows()
    assert rows[public.PEOPLE].failed == "Whimsy's copy could not be had: ClientResponseError"
    assert list(rows[public.PEOPLE].seen) == ["people_count"]
    assert rows[public.PROJECTS].failed == "not built here"


async def test_no_value_of_either_file_is_kept(whimsy) -> None:
    whimsy[public.PEOPLE] = {**PEOPLE, "people": {"amy": {**PEOPLE["people"]["amy"], "name": "Amy Else"}}}

    await comparison.compare(NOW)

    kept = json.dumps({name: [row.seen, row.failed] for name, row in (await _rows()).items()})
    assert "Amy" not in kept


async def test_without_whimsy_configured_nothing_is_compared(running_app, monkeypatch) -> None:
    monkeypatch.setattr(config.get(), "whimsy", None)
    _ours(monkeypatch, public.GROUPS, GROUPS)

    await comparison.compare(NOW)

    assert await _rows() == {}


def test_whimsy_is_reached_over_https_alone() -> None:
    with pytest.raises(pydantic.ValidationError):
        config.WhimsyConfig(url="http://whimsy.apache.org")
    assert config.WhimsyConfig(url="https://whimsy.apache.org/").url == "https://whimsy.apache.org"


async def test_an_admin_reads_where_each_file_differs_and_nothing_it_holds(whimsy, authenticated_client) -> None:
    whimsy[public.GROUPS] = GROUPS
    whimsy[public.PEOPLE] = {**PEOPLE, "people": {"amy": {**PEOPLE["people"]["amy"], "name": "Amy Else"}}}
    await comparison.compare(NOW)
    await comparison.compare(datetime.datetime.now(datetime.UTC) + comparison.LASTING)
    client = await authenticated_client("zed", "admin")

    page = await (await client.get("/admin/public-comparison")).get_data(as_text=True)

    people = page[page.index(f'data-testid="comparison-{public.PEOPLE}"') :].split("</section>")[0]
    assert "people/amy/name" in people and "1 lasting difference" in people
    assert "Amy" not in page
    groups = page[page.index(f'data-testid="comparison-{public.GROUPS}"') :].split("</section>")[0]
    assert "Since " in groups


async def test_only_an_admin_reads_the_comparison(whimsy, authenticated_client) -> None:
    client = await authenticated_client("somebody", "secretary")

    assert (await client.get("/admin/public-comparison")).status_code == 403


async def test_the_public_files_page_says_what_the_comparison_found(whimsy, authenticated_client) -> None:
    whimsy[public.GROUPS] = GROUPS
    whimsy[public.PEOPLE] = {**PEOPLE, "people_count": 2}
    await comparison.compare(NOW)
    await comparison.compare(datetime.datetime.now(datetime.UTC) + comparison.LASTING)
    client = await authenticated_client("somebody-else")

    page = await (await client.get("/public-files")).get_data(as_text=True)

    def row(name: str) -> str:
        return page[page.index(f'data-testid="public-file-{name}"') :].split("</tr>")[0]

    assert "Agrees with Whimsy since" in row(public.GROUPS)
    assert "Differs from Whimsy" in row(public.PEOPLE) and "in 1 place<" in row(public.PEOPLE)


async def test_without_whimsy_the_public_files_page_says_nothing_of_a_comparison(
    running_app, authenticated_client, monkeypatch
) -> None:
    monkeypatch.setattr(config.get(), "whimsy", None)
    client = await authenticated_client("somebody-else")

    page = await (await client.get("/public-files")).get_data(as_text=True)

    assert 'data-testid="public-file-compared"' not in page
