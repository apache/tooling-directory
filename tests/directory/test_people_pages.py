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

"""The people pages (`app.client.people`): the committer search's page, and one person's page - what LDAP holds of the
account, their standing from BAT core, and where their own record is."""

from __future__ import annotations

import re

import bonsai
import pytest

from app import config
from app.directory import people
from tests.fakes.cases import ldap_at
from tests.fakes.ldap import PROJECTS, SERVICES, person_dn

ACCOUNTS = {
    "jorn": {"cn": ["Jessica Orn"], "mail": ["jorn@example.org"]},
    "dle": {"cn": ["Đồng Lễ"]},
}


@pytest.fixture
async def world(running_app, monkeypatch, bat):
    """LDAP holding jorn, the owner of whimsy and in pmc-chairs, and dle; BAT's members.txt listing jorn as emeritus."""
    server = ldap_at(monkeypatch, ACCOUNTS)
    server.put(
        f"cn=whimsy,{PROJECTS}",
        objectClass=["groupOfNames"],
        cn=["whimsy"],
        member=[person_dn("jorn")],
        owner=[person_dn("jorn")],
    )
    # a member and not an owner, so that Owner is seen to mark the one group and not every group
    server.put(f"cn=arbustum,{PROJECTS}", objectClass=["groupOfNames"], cn=["arbustum"], member=[person_dn("jorn")])
    server.put(f"cn=pmc-chairs,{SERVICES}", objectClass=["groupOfNames"], cn=["pmc-chairs"], member=[person_dn("jorn")])
    async with running_app.app_context():
        await people.refresh()
    bat.standings["jorn"] = "emeritus"
    return bat


def _within(page: str, testid: str) -> str:
    """The element the page marks `data-testid=testid`, up to the end of the list it is."""
    start = page.index(f'data-testid="{testid}"')
    return page[start : page.index("</ul>", start)]


def _text(page: str) -> str:
    """The page as a reader reads it: one space wherever the template breaks a line."""
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


async def _page(client, uid: str) -> tuple[int, str]:
    response = await client.get(f"/people/{uid}")
    return response.status_code, await response.get_data(as_text=True)


async def test_anyone_signed_in_reads_a_person_s_page(authenticated_client, world) -> None:
    client = await authenticated_client("somebody-else")

    status, page = await _page(client, "jorn")
    text = _text(page)

    assert status == 200
    assert "Jessica Orn" in text
    assert "An emeritus member of the Foundation." in text and "Emeritus" in text
    assert 'href="mailto:jorn@example.org"' in page
    projects = _within(page, "person-projects")
    assert re.search(r"whimsy\s*</span>\s*<span class=\"bat-office\">Owner</span>", projects)
    assert re.search(r"arbustum\s*</span>\s*</li>", projects), "a group jorn does not own is not marked Owner"
    # asked of the list: the hint above it names cn=pmc-chairs whatever the account is in
    assert "pmc-chairs" in _text(_within(page, "person-services"))


async def test_the_directory_asks_bat_with_its_jwt(authenticated_client, world) -> None:
    client = await authenticated_client("somebody-else")

    await _page(client, "jorn")

    assert world.presented and world.presented[-1] is not None and world.presented[-1].startswith("Bearer ")


async def test_a_person_members_txt_does_not_list_is_said_to_be_no_member(authenticated_client, world) -> None:
    client = await authenticated_client("somebody-else")

    _, page = await _page(client, "dle")

    assert "Not a member of the Foundation." in _text(page)
    assert "bat-person-status" not in page


async def test_a_standing_bat_cannot_say_is_said_so_and_not_guessed(authenticated_client, world) -> None:
    world.members_txt = False
    client = await authenticated_client("somebody-else")

    status, page = await _page(client, "jorn")

    assert status == 200
    assert "BAT cannot say just now." in _text(page)
    assert "member of the Foundation" not in _text(page)


async def test_groups_ldap_cannot_give_leave_the_rest_of_the_page(authenticated_client, world, monkeypatch) -> None:
    async def unreadable(_uid):
        raise bonsai.LDAPError("down")

    monkeypatch.setattr(people, "groups_of", unreadable)
    client = await authenticated_client("somebody-else")

    status, page = await _page(client, "jorn")

    assert status == 200
    assert "LDAP cannot be read just now." in _text(page)
    assert "Jessica Orn" in _text(page)


@pytest.mark.parametrize(
    ("reader", "roles", "words"),
    [("jorn", "", "Your legal name"), ("ada", "secretary", "Their legal name")],
    ids=["the person", "the Secretary"],
)
async def test_the_person_and_the_secretary_are_pointed_at_the_record_on_bat(
    authenticated_client, world, monkeypatch, reader, roles, words
) -> None:
    monkeypatch.setattr(config.get().agenda, "public_url", "https://agenda.example.org")
    client = await authenticated_client(reader, roles)

    _, page = await _page(client, "jorn")

    assert words in _text(page)
    assert 'href="https://agenda.example.org/users/jorn"' in page


async def test_nobody_else_is_pointed_at_it_nor_anybody_without_bat_s_public_url(
    authenticated_client, world, monkeypatch
) -> None:
    other = await authenticated_client("somebody-else", "admin")
    monkeypatch.setattr(config.get().agenda, "public_url", "https://agenda.example.org")
    assert "legal name" not in _text((await _page(other, "jorn"))[1])

    monkeypatch.setattr(config.get().agenda, "public_url", None)
    own = await authenticated_client("jorn")
    assert "legal name" not in _text((await _page(own, "jorn"))[1])


async def test_a_uid_with_no_account_is_404(authenticated_client, world) -> None:
    client = await authenticated_client("somebody-else")

    assert (await client.get("/people/nobody-by-this-uid")).status_code == 404


async def test_before_the_directory_has_read_ldap_the_page_says_so(authenticated_client, monkeypatch) -> None:
    def not_read(_uid):
        raise people.NotReadError("the directory has not read LDAP yet")

    monkeypatch.setattr(people, "find", not_read)
    client = await authenticated_client("somebody-else")

    status, page = await _page(client, "jorn")

    assert status == 503
    assert "The directory has not read LDAP yet" in _text(page)


async def test_the_search_page_holds_its_island(authenticated_client) -> None:
    client = await authenticated_client("somebody-else")

    response = await client.get("/people")

    assert response.status_code == 200
    assert 'id="people-search"' in await response.get_data(as_text=True)


@pytest.mark.parametrize("path", ["/people", "/people/jorn"])
async def test_somebody_signed_out_is_sent_to_sign_in(running_app, path) -> None:
    response = await running_app.test_client().get(path)

    assert (response.status_code, response.headers.get("Location")) == (302, f"/auth?login={path}")
