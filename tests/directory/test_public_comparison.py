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

import asyncio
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


def _every(minutes: int) -> datetime.timedelta:
    return datetime.timedelta(minutes=minutes)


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
    assert late.seen["people/amy/name"]["first"] == (NOW + datetime.timedelta(minutes=15)).isoformat()


async def test_a_difference_gone_before_it_lasted_leaves_the_agreement_as_it_was(whimsy) -> None:
    whimsy[public.GROUPS] = {**GROUPS, "group_count": 2}
    await comparison.compare(NOW)
    whimsy[public.GROUPS] = GROUPS

    await comparison.compare(NOW + datetime.timedelta(minutes=30))

    row = (await _rows())[public.GROUPS]
    assert (comparison.lasting(row, NOW + datetime.timedelta(minutes=30)), row.agrees_since) == ([], NOW)


async def test_agreement_starts_again_once_a_lasting_difference_has_not_been_seen_for_lasting(whimsy) -> None:
    whimsy[public.GROUPS] = {**GROUPS, "group_count": 2}
    await comparison.compare(NOW)
    await comparison.compare(NOW + comparison.LASTING)
    whimsy[public.GROUPS] = GROUPS
    soon = NOW + comparison.LASTING + datetime.timedelta(minutes=15)
    again = NOW + 2 * comparison.LASTING

    await comparison.compare(soon)
    still = (await _rows())[public.GROUPS].agrees_since
    await comparison.compare(again)

    # gone, but kept for LASTING: one that comes and goes still counts
    assert still is None
    assert (await _rows())[public.GROUPS].agrees_since == again


async def test_a_file_not_built_or_not_had_from_whimsy_is_not_compared_and_keeps_what_was_found(whimsy) -> None:
    whimsy[public.PEOPLE] = {**PEOPLE, "people_count": 2}
    await comparison.compare(NOW)
    del whimsy[public.PEOPLE]

    await comparison.compare(NOW + datetime.timedelta(minutes=15))

    rows = await _rows()
    assert rows[public.PEOPLE].failed == "Whimsy's copy could not be had: ValueError"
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
    now = datetime.datetime.now(datetime.UTC)
    await comparison.compare(now - comparison.LASTING - _every(1))
    await comparison.compare(now)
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
    now = datetime.datetime.now(datetime.UTC)
    await comparison.compare(now - comparison.LASTING - _every(1))
    await comparison.compare(now)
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


async def test_an_agreement_starts_again_after_a_gap_without_comparison_and_not_after_a_short_one(whimsy) -> None:
    whimsy[public.GROUPS] = GROUPS
    await comparison.compare(NOW)
    del whimsy[public.GROUPS]
    await comparison.compare(NOW + _every(15))
    whimsy[public.GROUPS] = GROUPS
    await comparison.compare(NOW + _every(30))
    short = (await _rows())[public.GROUPS].agrees_since
    del whimsy[public.GROUPS]
    for minutes in range(45, 45 + 15 * 12, 15):
        await comparison.compare(NOW + _every(minutes))
    whimsy[public.GROUPS] = GROUPS
    back = NOW + _every(45 + 15 * 12)

    await comparison.compare(back)

    assert short == NOW
    # three hours with nothing compared: nothing is known of them
    assert (await _rows())[public.GROUPS].agrees_since == back


async def test_a_series_of_short_lags_at_one_place_never_counts(whimsy) -> None:
    """Whimsy an hour behind while a roster grows every quarter: each pair of values lasts less than LASTING."""
    for step in range(12):
        _ours_now = {**GROUPS, "groups": {"member": {"roster": [f"u{n}" for n in range(step + 4)]}}}
        public._PUBLISHED[public.GROUPS] = public.Published(public.as_published(_ours_now), NOW)
        whimsy[public.GROUPS] = {**GROUPS, "groups": {"member": {"roster": [f"u{n}" for n in range(max(step, 0))]}}}
        await comparison.compare(NOW + _every(15 * step))

    row = (await _rows())[public.GROUPS]
    assert comparison.lasting(row, NOW + _every(15 * 11)) == []
    assert row.agrees_since == NOW


async def test_a_difference_that_comes_and_goes_still_counts(whimsy) -> None:
    for step in range(10):
        whimsy[public.GROUPS] = {**GROUPS, "group_count": 2} if step % 2 == 0 else GROUPS
        await comparison.compare(NOW + _every(15 * step))

    row = (await _rows())[public.GROUPS]
    assert comparison.lasting(row, NOW + _every(15 * 9)) == ["group_count"]
    assert row.agrees_since is None


@pytest.mark.parametrize(
    ("answer", "failed"),
    [
        (web.Response(text="<html>maintenance</html>", content_type="text/html"), "JSONDecodeError"),
        (web.Response(status=302, headers={"Location": "https://example.invalid/elsewhere"}), "ValueError"),
    ],
    ids=["a page that is not json", "a redirect"],
)
async def test_an_answer_that_is_no_file_is_not_compared(running_app, monkeypatch, answer, failed) -> None:
    async def served(_request: web.Request) -> web.StreamResponse:
        return answer

    app = web.Application()
    app.router.add_get("/public/{name}", served)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        monkeypatch.setattr(config.get(), "whimsy", config.WhimsyConfig(url=f"http://127.0.0.1:{server.port}"))
        _ours(monkeypatch, public.GROUPS, GROUPS)
        await comparison.compare(NOW)
    finally:
        await server.close()

    assert (await _rows())[public.GROUPS].failed == f"Whimsy's copy could not be had: {failed}"


async def test_a_file_that_is_not_a_mapping_differs_whole(whimsy) -> None:
    whimsy[public.GROUPS] = []

    await comparison.compare(NOW)

    assert list((await _rows())[public.GROUPS].seen) == ["(the whole file)"]


async def test_the_first_comparison_that_fails_says_nothing_is_compared_yet(whimsy, authenticated_client) -> None:
    await comparison.compare(NOW)
    client = await authenticated_client("zed", "admin")

    public_page = await (await client.get("/public-files")).get_data(as_text=True)
    admin_page = await (await client.get("/admin/public-comparison")).get_data(as_text=True)

    assert "Not compared with Whimsy yet" in public_page and "Differs" not in public_page
    groups = admin_page[admin_page.index(f'data-testid="comparison-{public.GROUPS}"') :].split("</section>")[0]
    assert "Not compared yet" in groups and "lasting" not in groups


async def test_a_file_whose_comparison_fails_says_since_when_nothing_is_compared(whimsy, authenticated_client) -> None:
    whimsy[public.GROUPS] = GROUPS
    now = datetime.datetime.now(datetime.UTC)
    await comparison.compare(now - _every(15))
    del whimsy[public.GROUPS]
    await comparison.compare(now)
    client = await authenticated_client("zed", "admin")

    public_page = await (await client.get("/public-files")).get_data(as_text=True)
    admin_page = await (await client.get("/admin/public-comparison")).get_data(as_text=True)

    groups = public_page[public_page.index(f'data-testid="public-file-{public.GROUPS}"') :].split("</tr>")[0]
    assert "Not compared with Whimsy since" in groups and "Agrees" not in groups
    assert "Not known: nothing compared since" in admin_page


async def test_the_page_lists_the_first_differences_and_counts_the_rest(whimsy, authenticated_client) -> None:
    many = {"people_count": 1, "people": {f"u{n:04}": {"name": "x"} for n in range(250)}}
    public._PUBLISHED[public.PEOPLE] = public.Published(public.as_published(many), NOW)
    whimsy[public.PEOPLE] = {"people_count": 1, "people": {}}
    now = datetime.datetime.now(datetime.UTC)
    await comparison.compare(now - comparison.LASTING - _every(1))
    whimsy[public.PEOPLE] = {"people_count": 2, "people": {}}
    await comparison.compare(now)
    client = await authenticated_client("zed", "admin")

    page = await (await client.get("/admin/public-comparison")).get_data(as_text=True)

    people = page[page.index(f'data-testid="comparison-{public.PEOPLE}"') :].split("</section>")[0]
    assert people.count('<li class="bat-ldap-cn">') == 200
    assert "And 50 more." in people
    # people_count changed its pair of values, and starts its time again
    assert "1 more seen recently" in people


async def test_each_build_is_followed_by_a_comparison(monkeypatch) -> None:
    from app import tasks

    done: list[str] = []

    async def build() -> None:
        done.append("build")

    async def compare() -> None:
        done.append("compare")

    monkeypatch.setattr(public, "build", build)
    monkeypatch.setattr(comparison, "compare", compare)

    await tasks.build_the_public_files()

    assert done == ["build", "compare"]


@contextlib.asynccontextmanager
async def _streamed(body: bytes, size: int, *, endless: bool = False) -> AsyncIterator[str]:
    """Whimsy on loopback, sending `body` at /public/people.json in writes of `size` bytes, a moment apart, as a file
    of a megabyte arrives from it: not in one read. `endless`, and it goes on sending `body` and never ends."""

    async def served(request: web.Request) -> web.StreamResponse:
        answer = web.StreamResponse(headers={"Content-Type": "application/json"})
        await answer.prepare(request)
        while True:
            for start in range(0, len(body), size):
                await answer.write(body[start : start + size])
                await asyncio.sleep(0.01)
            if not endless:
                break
        await answer.write_eof()
        return answer

    app = web.Application()
    app.router.add_get("/public/people.json", served)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://127.0.0.1:{server.port}"
    finally:
        await server.close()


LARGE = {"people_count": 20000, "people": {f"uid{n}": {"name": f"Person {n}"} for n in range(20000)}}


async def test_a_file_that_arrives_in_pieces_is_read_to_its_end() -> None:
    """Whimsy's public_ldap_people.json is over a megabyte, and arrives in many reads."""
    body = json.dumps(LARGE).encode()
    async with _streamed(body, size=len(body) // 20) as url:
        assert await comparison._whimsys(url, "people.json") == LARGE


async def test_a_file_larger_than_the_largest_is_refused_while_it_arrives(monkeypatch) -> None:
    """Refused once it has gone past the largest, not once it has all arrived: this one never ends, and the read
    would wait for it until the timeout."""
    monkeypatch.setattr(comparison, "LARGEST", 1000)
    monkeypatch.setattr(comparison, "ASKED_FOR", 2.0)
    async with _streamed(b"[" + b"0," * 100, size=100, endless=True) as url:
        with pytest.raises(ValueError, match="larger than 1000 bytes"):
            await comparison._whimsys(url, "people.json")


@pytest.mark.parametrize(("length", "refused"), [(1000, False), (1001, True)], ids=["the largest", "one byte more"])
async def test_a_file_of_the_largest_size_is_read_and_one_byte_more_is_not(
    monkeypatch, length: int, refused: bool
) -> None:
    monkeypatch.setattr(comparison, "LARGEST", 1000)
    body = b'"' + b"a" * (length - 2) + b'"'
    async with _streamed(body, size=300) as url:
        if refused:
            with pytest.raises(ValueError, match="larger than 1000 bytes"):
                await comparison._whimsys(url, "people.json")
        else:
            assert await comparison._whimsys(url, "people.json") == "a" * (length - 2)
