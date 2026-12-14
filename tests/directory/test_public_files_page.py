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

"""The page of the public files, `/public-files` (`app.client.public_files`): for anyone signed in, each file with
where it is, what it lists, and when it last changed - or that it is not built yet."""

from __future__ import annotations

import datetime
import re

import pytest

from app.client import public_files
from app.directory import public


@pytest.fixture(autouse=True)
def forgotten():
    public.forget()
    yield
    public.forget()


def _rows(page: str) -> list[str]:
    return re.findall(r'data-testid="public-file-([^"]+)"', page)


def _row(page: str, name: str) -> str:
    return page[page.index(f'data-testid="public-file-{name}"') :].split("</tr>")[0]


async def test_anyone_signed_in_reads_the_five_files_by_name_as_whimsy_lists_them(authenticated_client) -> None:
    client = await authenticated_client("somebody-else")

    response = await client.get("/public-files")
    page = await response.get_data(as_text=True)

    assert response.status_code == 200
    assert _rows(page) == sorted(public.FILES)
    for name in public.FILES:
        # each row links to its own file
        assert f'href="/public/{name}"' in _row(page, name)


async def test_a_file_built_says_when_it_last_changed_when_it_was_built_and_how_big_it_is(
    authenticated_client, monkeypatch
) -> None:
    changed = datetime.datetime(2026, 12, 14, 9, 5, tzinfo=datetime.UTC)
    monkeypatch.setitem(public._PUBLISHED, public.GROUPS, public.Published(b"x" * 2_400, changed))
    monkeypatch.setitem(public._BUILT, public.GROUPS, datetime.datetime(2026, 12, 14, 20, 15, tzinfo=datetime.UTC))
    client = await authenticated_client("somebody-else")

    page = await (await client.get("/public-files")).get_data(as_text=True)

    groups = _row(page, public.GROUPS)
    assert '<time datetime="2026-12-14T09:05:00+00:00">Mon 14 Dec 2026, 09:05 UTC</time>' in groups
    assert "Built <time" in groups and "Mon 14 Dec 2026, 20:15 UTC" in groups
    assert "2 kB" in groups
    assert "Not built" not in groups
    assert "Not built" in _row(page, public.PEOPLE)


async def test_a_file_kept_from_before_a_restart_says_it_is_not_built_since(authenticated_client, monkeypatch) -> None:
    changed = datetime.datetime(2026, 12, 14, 9, 5, tzinfo=datetime.UTC)
    monkeypatch.setitem(public._PUBLISHED, public.GROUPS, public.Published(b"{}", changed))
    client = await authenticated_client("somebody-else")

    page = await (await client.get("/public-files")).get_data(as_text=True)

    assert "not built since" in _row(page, public.GROUPS)


async def test_a_build_records_when_it_made_a_file_whether_or_not_it_changed(app, monkeypatch) -> None:
    first = datetime.datetime(2026, 12, 14, 9, 0, tzinfo=datetime.UTC)
    later = datetime.datetime(2026, 12, 14, 9, 15, tzinfo=datetime.UTC)
    monkeypatch.setattr(public, "_keep", lambda *_args: None)

    public._publish(public.GROUPS, {"same": 1}, first)
    public._publish(public.GROUPS, {"same": 1}, later)

    held = public.served(public.GROUPS)
    assert held is not None
    assert (held.changed_at, public.built(public.GROUPS)) == (first, later)


@pytest.mark.parametrize(
    ("octets", "said"),
    [(1, "1 kB"), (999_499, "999 kB"), (999_500, "1.0 MB"), (1_000_000, "1.0 MB"), (3_250_000, "3.2 MB")],
)
def test_a_size_is_said_in_kb_below_a_megabyte_and_in_mb_above(octets: int, said: str) -> None:
    assert public_files._size(octets) == said


async def test_the_sidebar_reaches_the_page(authenticated_client) -> None:
    client = await authenticated_client("somebody-else")

    page = await (await client.get("/people")).get_data(as_text=True)

    sidebar = page[page.index('<nav id="app-sidebar"') : page.index("</nav>")]
    assert 'href="/public-files"' in sidebar


async def test_somebody_signed_out_is_sent_to_sign_in(running_app) -> None:
    response = await running_app.test_client().get("/public-files")

    assert (response.status_code, response.headers.get("Location")) == (302, "/auth?login=/public-files")
