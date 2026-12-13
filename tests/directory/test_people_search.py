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

"""The committer search, `GET /api/directory/search?q=`: uids and public names, to anyone signed in."""

from __future__ import annotations

import pytest

from app.directory import people

# Each rank's uid sorts before the rank above it, so an order by uid alone would be wrong: abe holds "zed" inside a
# word, bob has a word that starts with it, and zed and zedd start with it.
ACCOUNTS = {
    person.uid: person
    for person in (
        people.Person("zedd", "Zed Two", ()),
        people.Person("zed", "Zoë Ångström", ("zed@example.net",)),
        people.Person("bob", "Bob Zedekiah", ()),
        people.Person("abe", "Abe Lazed", ()),
        people.Person("cat", None, ()),
    )
}


@pytest.fixture
def known(monkeypatch) -> None:
    monkeypatch.setattr(people, "known", lambda: ACCOUNTS)


async def _search(client, term: str):
    response = await client.get("/api/directory/search", query_string={"q": term})
    return response.status_code, await response.get_json()


async def test_anyone_signed_in_finds_accounts_by_uid_or_name_ranked(authenticated_client, known) -> None:
    client = await authenticated_client("nobody-in-particular")

    status, found = await _search(client, "zed")

    assert status == 200
    # uids that start with it, the uid itself first; then a name with a word that does; then a name that only holds it
    assert [person["uid"] for person in found] == ["zed", "zedd", "bob", "abe"]


async def test_the_answer_is_a_uid_and_a_public_name_and_never_an_address(authenticated_client, known) -> None:
    client = await authenticated_client("nobody-in-particular")

    _, found = await _search(client, "zed")

    assert found[0] == {"uid": "zed", "name": "Zoë Ångström"}
    assert all(set(person) == {"uid", "name"} for person in found)


async def test_case_and_the_marks_on_letters_do_not_matter(authenticated_client, known) -> None:
    client = await authenticated_client("nobody-in-particular")

    for term in ("zoe", "ANGSTROM", "Ångs"):
        _, found = await _search(client, term)
        assert [person["uid"] for person in found] == ["zed"], term


async def test_one_letter_finds_nobody_rather_than_everybody(authenticated_client, known) -> None:
    client = await authenticated_client("nobody-in-particular")

    assert await _search(client, " z ") == (200, [])


async def test_a_search_answers_at_most_its_limit(authenticated_client, monkeypatch) -> None:
    many = {f"user{n:03}": people.Person(f"user{n:03}", None, ()) for n in range(people.SEARCHED_AT_ONCE + 5)}
    monkeypatch.setattr(people, "known", lambda: many)
    client = await authenticated_client("nobody-in-particular")

    _, found = await _search(client, "user")

    assert len(found) == people.SEARCHED_AT_ONCE
    assert found[0]["uid"] == "user000"


async def test_before_the_directory_has_read_ldap_the_answer_is_503(authenticated_client, monkeypatch) -> None:
    def not_read():
        raise people.NotReadError("the directory has not read LDAP yet")

    monkeypatch.setattr(people, "known", not_read)
    client = await authenticated_client("nobody-in-particular")

    assert (await client.get("/api/directory/search?q=zed")).status_code == 503


async def test_without_a_session_the_search_is_refused(running_app, known) -> None:
    rules = {rule.rule: rule.endpoint for rule in running_app.url_map.iter_rules()}
    assert rules.get("/api/directory/search") == "api.directory_search"

    assert (await running_app.test_client().get("/api/directory/search?q=zed")).status_code == 403


def test_the_accounts_are_folded_once_a_reading_and_not_once_a_search(monkeypatch) -> None:
    folded: list[str] = []
    real = people._folded
    monkeypatch.setattr(people, "_folded", lambda text: folded.append(text) or real(text))
    monkeypatch.setattr(people, "_FOLDED", people._Folded())
    monkeypatch.setattr(people, "known", lambda: ACCOUNTS)

    people.search("zed")
    first = len(folded)
    people.search("bob")
    # the term, and nothing of the accounts
    assert len(folded) - first == 1

    again = dict(ACCOUNTS)
    monkeypatch.setattr(people, "known", lambda: again)
    people.search("zed")
    # another reading is folded anew: each uid and each name, and the term
    assert len(folded) - first - 1 == 2 * len(again) + 1
