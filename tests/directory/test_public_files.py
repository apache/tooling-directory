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

"""The public files, `/public/public_ldap_*.json`, in the shapes Whimsy's `www/roster/public_ldap_*.rb` write them:
each built from LDAP in memory, BAT's public names and the roster's bodies and podlings, and served to anybody."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Any

import pytest

from app import config
from app.directory import people, public
from tests.fakes.cases import ldap_at
from tests.fakes.ldap import PROJECTS, SERVICES, person_dn
from tests.fakes.serving import SecretaryRecordsFake

GROUPS = "ou=groups,dc=apache,dc=org"
AUTH = "ou=auth,ou=groups,dc=apache,dc=org"
BY = "uid=root,ou=people,dc=apache,dc=org"

ACCOUNTS: dict[str, dict[str, list[str]]] = {
    "zed": {
        "cn": ["Zoë Ångström"],
        "loginShell": ["/bin/bash"],
        "asf-personalURL": ["https://zed.example/b", "https://zed.example/a"],
        "asf-pgpKeyFingerprint": ["FFFF 0000", "0000 FFFF"],
        "createTimestamp": ["20250301120000Z"],
    },
    "amy": {"cn": ["Amy Cn"], "loginShell": ["/bin/bash"], "createTimestamp": ["20090519000000Z"]},
    "bob": {
        "cn": ["Bob"],
        "loginShell": ["/usr/sbin/nologin"],
        "asf-personalURL": ["https://bob.example"],
        "createTimestamp": ["20240115093000Z"],
    },
    "mia": {"cn": ["Mia"], "createTimestamp": ["20260101000000Z"]},
    "apldaptest": {"cn": ["test"], "loginShell": ["/bin/bash"], "createTimestamp": ["20100101000000Z"]},
}
"""zed with urls and fingerprints out of order, amy dated the day LDAP moved, bob who may not log in, mia with no
shell at all - and the test account Whimsy leaves out."""

NAMES = {"amy": "Amy Public"}
"""What Secretary records gives as iclas.txt's public names: amy's differs from her cn, and nobody else has one."""


def _group(base: str, cn: str, modified: str, **people_in: list[str]) -> tuple[str, dict[str, list[str]]]:
    return f"cn={cn},{base}", {
        "cn": [cn],
        "createTimestamp": ["20100101000000Z"],
        "modifyTimestamp": [modified],
        "modifiersName": [BY],
        **people_in,
    }


def _dns(*uids: str) -> list[str]:
    return [person_dn(uid) for uid in uids]


ENTRIES = dict(
    [
        _group(GROUPS, "member", "20250101000000Z", memberUid=["zed", "amy"]),
        _group(GROUPS, "apldap", "20240101000000Z", memberUid=["bob"]),
        _group(PROJECTS, "arbustum", "20250202000000Z", member=_dns("zed", "amy", "bob"), owner=_dns("zed", "amy")),
        _group(PROJECTS, "brand", "20230101000000Z", member=_dns("mia"), owner=_dns("mia")),
        _group(PROJECTS, "seedling", "20240505000000Z", member=_dns("bob"), owner=_dns("amy")),
        _group(PROJECTS, "secretary", "20200101000000Z", member=_dns("amy"), owner=_dns("amy")),
        _group(PROJECTS, "apldap", "20260101000000Z", member=_dns("zed"), owner=_dns("zed")),
        _group(SERVICES, "tooling", "20240303000000Z", member=_dns("mia", "bob")),
        _group(SERVICES, "legacy", "20220101000000Z", memberUid=["zed"]),
        _group(SERVICES, "apldap", "20260101000000Z", member=_dns("zed")),
        _group(AUTH, "secretary", "20210101000000Z", member=_dns("amy")),
        _group(AUTH, "apldap", "20200101000000Z", member=_dns("bob")),
        _group(PROJECTS, "unixish", "20200101000000Z", memberUid=["zed"]),
    ]
)
"""A group of `ou=groups` and one Infra prefers not publicised; a PMC's project group, a committee's, a podling's, an
office's, and one with `memberUid` alone; a service group by dn and one by uid; two auth groups, one of them the
group Infra prefers not publicised, which the auth file publishes all the same."""

BODIES = (
    {"id": "arbustum", "kind": "pmc", "name": "Arbustum", "chair": "zed"},
    {"id": "brand", "kind": "presidents-committee", "name": "Brand Management", "chair": "mia"},
    {"id": "secretary", "kind": "executive-office", "name": "Secretary", "holder": "amy"},
)
PODLINGS = [{"id": "seedling", "name": "Seedling", "status": "current"}]


@pytest.fixture(autouse=True)
def forgotten():
    people.forget()
    public.forget()
    yield
    public.forget()


@pytest.fixture
async def secretary_records(running_app, monkeypatch):
    """Secretary records on loopback, where the app asks it."""
    async with SecretaryRecordsFake() as fake:
        monkeypatch.setattr(config.get(), "secretary_records", config.ServiceConfig(url=fake.url))
        yield fake


@pytest.fixture
def world(running_app, monkeypatch, secretary_records, roster_fake):
    """LDAP holding `ACCOUNTS` and `ENTRIES`, amy's date corrected, Secretary records giving `NAMES`, and the roster
    `BODIES` and `PODLINGS`."""
    server = ldap_at(monkeypatch, ACCOUNTS)
    for dn, attributes in ENTRIES.items():
        server.put(dn, objectClass=["groupOfNames"], **attributes)
    monkeypatch.setattr(people._CACHE, "corrections", {"amy": _Corrected("20030418104123Z")})
    secretary_records.public_names = dict(NAMES)
    roster_fake.lists(*BODIES)
    roster_fake.podlings = list(PODLINGS)
    reading = public.read

    async def out_of_order() -> public.Reading:
        """What LDAP answered, each list backwards: the fake answers in dn order, which is already the files'."""
        found = await reading()
        return public.Reading(**{field.name: getattr(found, field.name)[::-1] for field in dataclasses.fields(found)})

    monkeypatch.setattr(public, "read", out_of_order)
    return server


class _Corrected:
    def __init__(self, stamp: str) -> None:
        self.stamp = stamp


def _file(name: str) -> dict[str, Any]:
    held = public.served(name)
    assert held is not None, f"{name} was not built"
    return json.loads(held.content)


async def test_the_people_file_is_whimsys_shape(world) -> None:
    await public.build()

    assert _file(public.PEOPLE) == {
        "lastCreateTimestamp": "20260101000000Z",
        "people_count": 4,
        "people": {
            # iclas.txt's public name before LDAP's cn, and the corrected date before LDAP's
            "amy": {"name": "Amy Public", "createTimestamp": "20030418104123Z"},
            # no login: neither urls nor fingerprints
            "bob": {"name": "Bob", "createTimestamp": "20240115093000Z", "noLogin": True},
            "mia": {"name": "Mia", "createTimestamp": "20260101000000Z", "noLogin": True},
            "zed": {
                "name": "Zoë Ångström",
                "createTimestamp": "20250301120000Z",
                "urls": ["https://zed.example/a", "https://zed.example/b"],
                "key_fingerprints": ["0000 FFFF", "FFFF 0000"],
            },
        },
    }


async def test_the_groups_file_is_whimsys_shape_and_publishes_every_group(world) -> None:
    await public.build()

    assert _file(public.GROUPS) == {
        "lastTimestamp": "20250101000000Z",
        "group_count": 2,
        "roster_counts": {"apldap": 1, "member": 2},
        "groups": {
            "apldap": {
                "createTimestamp": "20100101000000Z",
                "modifyTimestamp": "20240101000000Z",
                "modifiedBy": f"{BY} @ 20240101000000Z",
                "roster_count": 1,
                "roster": ["bob"],
            },
            "member": {
                "createTimestamp": "20100101000000Z",
                "modifyTimestamp": "20250101000000Z",
                "modifiedBy": f"{BY} @ 20250101000000Z",
                "roster_count": 2,
                "roster": ["amy", "zed"],
            },
        },
    }


async def test_the_projects_file_marks_pmcs_officers_and_podlings_and_leaves_apldap_out(world) -> None:
    await public.build()

    found = _file(public.PROJECTS)

    assert found["lastTimestamp"] == "20250202000000Z"
    assert found["project_count"] == 5
    assert found["roster_counts"] == {
        "arbustum": {"members": 3, "owners": 2},
        "brand": {"members": 1, "owners": 1},
        "secretary": {"members": 1, "owners": 1},
        "seedling": {"members": 1, "owners": 1},
        "unixish": {"members": 0, "owners": 0},
    }
    assert found["projects"]["arbustum"] == {
        "createTimestamp": "20100101000000Z",
        "modifyTimestamp": "20250202000000Z",
        "modifiedBy": f"{BY} @ 20250202000000Z",
        "member_count": 3,
        "owner_count": 2,
        "members": ["amy", "bob", "zed"],
        "owners": ["amy", "zed"],
        "pmc": True,
    }
    # a committee by its chair; an office is no committee in Whimsy's list, and has none
    assert found["projects"]["brand"]["officer"] == "mia"
    assert "officer" not in found["projects"]["secretary"]
    # a project group's people are its `member`s alone, as Whimsy reads one
    assert found["projects"]["unixish"]["members"] == []
    assert "pmc" not in found["projects"]["brand"]
    assert found["projects"]["seedling"]["podling"] == "current"
    assert {"pmc", "officer"}.isdisjoint(found["projects"]["seedling"])


async def test_the_services_and_auth_files_read_member_then_memberuid_and_leave_apldap_out_of_services(world) -> None:
    await public.build()

    services, auth = _file(public.SERVICES), _file(public.AUTH)

    assert (services["service_count"], services["roster_counts"]) == (2, {"legacy": 1, "tooling": 2})
    assert services["services"]["tooling"]["roster"] == ["bob", "mia"]
    assert services["services"]["legacy"]["roster"] == ["zed"]
    assert services["lastTimestamp"] == "20240303000000Z"
    assert (auth["auth_count"], auth["roster_counts"]) == (2, {"apldap": 1, "secretary": 1})
    assert list(auth["auth"]["secretary"]) == [
        "createTimestamp",
        "modifyTimestamp",
        "modifiedBy",
        "roster_count",
        "roster",
    ]


async def test_each_file_keeps_whimsys_order_of_keys(world) -> None:
    await public.build()

    assert list(_file(public.PEOPLE)) == ["lastCreateTimestamp", "people_count", "people"]
    assert list(_file(public.PEOPLE)["people"]) == ["amy", "bob", "mia", "zed"]
    assert list(_file(public.GROUPS)) == ["lastTimestamp", "group_count", "roster_counts", "groups"]
    assert list(_file(public.PROJECTS)) == ["lastTimestamp", "project_count", "roster_counts", "projects"]
    assert list(_file(public.SERVICES)) == ["lastTimestamp", "service_count", "roster_counts", "services"]
    assert list(_file(public.AUTH)) == ["lastTimestamp", "auth_count", "roster_counts", "auth"]
    assert list(_file(public.PROJECTS)["projects"]["seedling"])[-1] == "podling"
    assert list(_file(public.GROUPS)["groups"]) == list(_file(public.GROUPS)["roster_counts"]) == ["apldap", "member"]
    assert list(_file(public.SERVICES)["services"]) == ["legacy", "tooling"]
    assert list(_file(public.AUTH)["auth"]) == ["apldap", "secretary"]


async def test_a_file_is_written_as_whimsy_writes_it(world) -> None:
    await public.build()

    held = public.served(public.PEOPLE)
    assert held is not None
    text = held.content.decode("utf-8")
    assert text.endswith("}\n")
    assert '  "people_count": 4,\n' in text
    # a letter outside ASCII as itself, as Ruby's JSON writes it
    assert "Zoë Ångström" in text
    projects = public.served(public.PROJECTS)
    assert projects is not None
    # a project's counts on one line, as Whimsy's `Counts#to_json` writes them
    assert '\n    "arbustum": {"members":3,"owners":2},\n' in projects.content.decode("utf-8")


async def test_without_the_names_the_people_file_is_left_as_it_was(world, secretary_records) -> None:
    await public.build()
    before = public.served(public.PEOPLE)
    secretary_records.unavailable()
    world.put(person_dn("new"), objectClass=["person"], uid=["new"], cn=["New"], createTimestamp=["20261201000000Z"])

    await public.build()

    assert public.served(public.PEOPLE) == before
    assert "new" not in _file(public.PEOPLE)["people"]


async def test_without_the_roster_the_projects_file_is_never_built_and_the_rest_are(world, roster_fake) -> None:
    roster_fake.current = None

    await public.build()

    assert public.served(public.PROJECTS) is None
    assert {name for name in public.FILES if public.served(name) is not None} == set(public.FILES) - {public.PROJECTS}


async def test_a_file_that_holds_what_it_held_keeps_when_it_changed(world) -> None:
    await public.build()
    first = public.served(public.GROUPS)

    await public.build()

    assert public.served(public.GROUPS) == first


async def test_anybody_reads_a_file_from_any_origin(world, running_app) -> None:
    await public.build()

    response = await running_app.test_client().get("/public/public_ldap_people.json")

    assert response.status_code == 200
    assert response.content_type == "application/json"
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert json.loads(await response.get_data()) == _file(public.PEOPLE)


async def test_a_reader_that_has_the_file_is_told_it_has_not_changed(world, running_app) -> None:
    await public.build()
    client = running_app.test_client()
    first = await client.get("/public/public_ldap_groups.json")

    again = await client.get(
        "/public/public_ldap_groups.json", headers={"If-Modified-Since": first.headers["Last-Modified"]}
    )

    assert again.status_code == 304
    by_etag = await client.get("/public/public_ldap_groups.json", headers={"If-None-Match": first.headers["ETag"]})
    assert by_etag.status_code == 304


async def test_a_file_never_built_is_not_served_as_empty(running_app) -> None:
    response = await running_app.test_client().get("/public/public_ldap_people.json")

    assert response.status_code == 503
    assert response.headers["Access-Control-Allow-Origin"] == "*"


async def test_only_the_five_files_are_served(running_app) -> None:
    response = await running_app.test_client().get("/public/member-info.json")

    assert response.status_code == 404


def test_a_build_without_ldap_builds_nothing(app) -> None:
    import asyncio

    asyncio.run(public.build())

    assert all(public.served(name) is None for name in public.FILES)


def test_a_stamp_is_published_as_written(app) -> None:
    assert people.stamp_of("amy", "not a time") == "not a time"
    assert people.stamp_of("amy", None) is None


async def test_when_ldap_cannot_be_read_every_file_is_left_as_it_was(world, monkeypatch) -> None:
    import bonsai

    await public.build()
    before = {name: public.served(name) for name in public.FILES}

    async def unreadable() -> public.Reading:
        raise bonsai.ConnectionError("LDAP is down")

    monkeypatch.setattr(public, "read", unreadable)
    await public.build()

    assert {name: public.served(name) for name in public.FILES} == before


async def test_names_not_as_the_route_writes_them_leave_the_people_file_unbuilt(world, secretary_records) -> None:
    secretary_records.answer(None, 200, {"public_names": {"amy": ["Amy", "Public"]}})

    await public.build()

    assert public.served(public.PEOPLE) is None
    assert public.served(public.GROUPS) is not None


async def test_without_secretary_records_configured_the_people_file_is_not_built(world, monkeypatch) -> None:
    monkeypatch.setattr(config.get(), "secretary_records", None)

    await public.build()

    assert public.served(public.PEOPLE) is None
    assert {name for name in public.FILES if public.served(name) is not None} == set(public.FILES) - {public.PEOPLE}


async def test_the_names_are_asked_with_the_directorys_jwt(world, secretary_records) -> None:
    await public.build()

    assert secretary_records.reached == ["public-names"]
    assert all(presented is not None and presented.startswith("Bearer ") for presented in secretary_records.presented)


async def test_a_reading_that_finds_nobody_leaves_the_people_file_as_it_was(world) -> None:
    await public.build()
    before = public.served(public.PEOPLE)
    for uid in ACCOUNTS:
        del world.entries[person_dn(uid).lower()]

    await public.build()

    assert public.served(public.PEOPLE) == before


async def test_one_build_at_a_time_so_an_older_one_never_puts_back_what_a_newer_one_replaced(
    world, monkeypatch
) -> None:
    from app.secretary_records import client as names_client

    answering = asyncio.Event()
    asked = 0

    async def slow_then_quick() -> dict[str, str]:
        nonlocal asked
        asked += 1
        if asked == 1:
            await answering.wait()
        return dict(NAMES)

    monkeypatch.setattr(names_client, "public_names", slow_then_quick)
    older = asyncio.create_task(public.build())
    await asyncio.sleep(0)
    world.put(person_dn("new"), objectClass=["person"], uid=["new"], cn=["New"], createTimestamp=["20261201000000Z"])
    newer = asyncio.create_task(public.build())
    await asyncio.sleep(0.05)
    answering.set()
    await asyncio.gather(older, newer)

    assert "new" in _file(public.PEOPLE)["people"]


async def test_a_restart_serves_the_files_the_last_build_kept(world) -> None:
    await public.build()
    before = {name: public.served(name) for name in public.FILES}

    public.forget()
    public.load()

    after = {name: public.served(name) for name in public.FILES}
    assert all(held is not None for held in after.values())
    assert {name: held.content for name, held in after.items() if held is not None} == {
        name: held.content for name, held in before.items() if held is not None
    }
    assert after[public.PEOPLE].changed_at == before[public.PEOPLE].changed_at  # type: ignore[union-attr]
