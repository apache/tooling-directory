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

"""The LDAP groups one account is in, as the directory answers them at
`GET /api/directory/people/<uid>/groups`: read from LDAP as asked, for an account the directory knows."""

from __future__ import annotations

import re
from typing import Any

import bonsai
import pytest

from app.directory import ldap, people

PEOPLE = "ou=people,dc=apache,dc=org"


def dn(uid: str) -> str:
    return f"uid={uid},{PEOPLE}"


GROUPS: dict[str, dict[str, dict[str, list[str]]]] = {
    ldap.Project.base(): {
        "arbustum": {"member": [dn("bt"), dn("rwest")], "owner": [dn("bt")]},
        "boyau": {"member": [dn("rwest")], "owner": []},
        "carrack": {"member": [dn("someone")], "owner": [dn("someone")]},
    },
    ldap.Service.base(): {
        "pmc-chairs": {"member": [dn("bt")]},
        "board": {"member": [dn("halldor")]},
        # service groups the roster does not decide, which the answer leaves out
        "infrastructure-root": {"member": [dn("bt")]},
        "tooling": {"member": [dn("rwest")]},
    },
}


class FakeConnection:
    """Answers a search for the groups holding a dn, as LDAP would: `member=` or `owner=` that dn."""

    def __init__(self) -> None:
        self.searches: list[tuple[str, str]] = []

    async def search(self, base: str, filter_exp: str, attrlist: list[str]) -> list[dict[str, list[str]]]:
        self.searches.append((base, filter_exp))
        asked = set(re.findall(r"\((member|owner)=([^)]+)\)", filter_exp))
        return [
            {"cn": [cn], **{k: v for k, v in group.items() if k in attrlist}}
            for cn, group in GROUPS.get(base, {}).items()
            if any(who in group.get(attribute, []) for attribute, who in asked)
        ]

    async def __aenter__(self) -> FakeConnection:
        return self

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False


@pytest.fixture
def known(monkeypatch) -> FakeConnection:
    """bt and rwest have accounts; nobody else does."""
    conn = FakeConnection()
    monkeypatch.setattr(ldap, "connect", lambda: conn)
    accounts = {uid: people.Person(uid, name, ()) for uid, name in (("bt", "Bea Tree"), ("rwest", "Rae West"))}
    monkeypatch.setattr(people, "find", accounts.get)
    return conn


async def test_the_groups_of_an_account_are_each_project_with_whether_it_owns_it_and_board_or_pmc_chairs(
    authenticated_client, known
) -> None:
    client = await authenticated_client("jorn")

    bt = await client.get("/api/directory/people/bt/groups")
    rwest = await client.get("/api/directory/people/rwest/groups")

    assert bt.status_code == 200
    assert await bt.get_json() == {
        "uid": "bt",
        "projects": [{"cn": "arbustum", "owner": True}],
        "services": ["pmc-chairs"],
    }
    assert await rwest.get_json() == {
        "uid": "rwest",
        "projects": [{"cn": "arbustum", "owner": False}, {"cn": "boyau", "owner": False}],
        "services": [],
    }


async def test_no_account_is_404_and_ldap_is_not_asked(authenticated_client, known) -> None:
    response = await (await authenticated_client("jorn")).get("/api/directory/people/nobody/groups")

    assert response.status_code == 404
    # the route's own answer, not the API's catch-all
    assert await response.get_json() == {"error": "no account nobody"}
    assert known.searches == []


async def test_before_the_directory_has_read_ldap_the_answer_is_503(authenticated_client, monkeypatch) -> None:
    def unread(_uid: str) -> None:
        raise people.NotReadError("the directory has not read LDAP yet")

    monkeypatch.setattr(people, "find", unread)

    assert (await (await authenticated_client("jorn")).get("/api/directory/people/bt/groups")).status_code == 503


async def test_ldap_that_cannot_be_read_now_is_503(authenticated_client, known, monkeypatch) -> None:
    async def refuse(*_args: Any) -> list[Any]:
        raise bonsai.ConnectionError("LDAP is down")

    monkeypatch.setattr(known, "search", refuse)

    assert (await (await authenticated_client("jorn")).get("/api/directory/people/bt/groups")).status_code == 503


async def test_without_a_session_the_groups_are_refused(running_app) -> None:
    response = await running_app.test_client().get("/api/directory/people/bt/groups")

    # asked of the map too: the API answers any path 403 without a session, a route or not
    rules = {rule.rule: rule.endpoint for rule in running_app.url_map.iter_rules()}
    assert rules.get("/api/directory/people/<uid>/groups") == "api.directory_person_groups"
    assert response.status_code == 403


async def test_ldap_is_asked_only_for_the_service_groups_the_roster_decides(authenticated_client, known) -> None:
    assert (await (await authenticated_client("jorn")).get("/api/directory/people/bt/groups")).status_code == 200

    services = [query for base, query in known.searches if base == ldap.Service.base()]
    assert services == [f"(&(member={dn('bt')})(|(cn=board)(cn=pmc-chairs)))"]
