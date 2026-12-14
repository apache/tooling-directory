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

"""When an account was made: LDAP's `createTimestamp`, and the corrections the directory answers before it where
LDAP gives `people.NOT_WHEN_MADE` (apache/tooling-migration#40)."""

from __future__ import annotations

import datetime
import hashlib
import re

import pytest

from app import db as database
from app.directory import ldap, people, service
from app.directory.tables import AccountCreated
from tests.fakes.cases import ldap_at

MOVED = "20090519000000Z"
"""When LDAP says it made an account that was made before it: `people.NOT_WHEN_MADE`."""

ACCOUNTS = {
    "old": {"cn": ["Old Hand"], "createTimestamp": [MOVED]},
    "lost": {"cn": ["Lost Date"], "createTimestamp": [MOVED]},
    "new": {"cn": ["New Comer"], "createTimestamp": ["20250301120000Z"]},
    "none": {"cn": ["No Stamp"]},
}
"""An account LDAP dates the day it was moved with a correction, one without, one LDAP dates rightly, and one it
does not date."""

EVERY_DAY = (datetime.date.min, datetime.date.max)

LOADED: str = "c4629b538fb9b69ec6dc08aa4aa3abbb87cf9fa4d3fd7099bd8f73772c81d2c8"
"""The sha256 of every correction migration 0003 loads, a line `uid stamp note` each, sorted: as compared, entry by
entry, with `override-dates.rb` at the Whimsy commit the data file names. A stamp changed is a date the directory
publishes that Whimsy does not, and a checksum keeps the uids out of the test."""


@pytest.fixture(autouse=True)
def forgotten() -> None:
    people.forget()


async def _correct(uid: str, stamp: str) -> None:
    async with database.session() as session:
        session.add(AccountCreated(uid=uid, stamp=stamp, source="test", note=None))
        await session.commit()


@pytest.fixture
async def read(running_app, monkeypatch) -> None:
    """`ACCOUNTS` in LDAP, `old` corrected to 18 April 2003, and both read as the app reads them."""
    ldap_at(monkeypatch, ACCOUNTS)
    await _correct("old", "20030418104123Z")
    await people.read_corrections()
    await people.refresh()


async def test_the_migrated_database_holds_whimsys_corrections_and_none_says_the_day_ldap_moved(running_app) -> None:
    held = await service.get_accounts_created()

    assert len(held) == 1995
    assert {row.source for row in held.values()} == {"whimsy:override-dates"}
    # the svn revision where the correction comes from the svn log, and one note in words
    assert sum(1 for row in held.values() if row.note is not None and re.fullmatch(r"r\d+", row.note)) == 593
    lines = sorted(f"{uid} {row.stamp} {row.note or ''}" for uid, row in held.items())
    assert hashlib.sha256("\n".join(lines).encode()).hexdigest() == LOADED
    days = {ldap.day_of(row.stamp, uid) for uid, row in held.items()}
    assert None not in days
    assert people.NOT_WHEN_MADE not in days


async def test_a_correction_is_answered_before_what_ldap_says(read) -> None:
    created = people.accounts_created(datetime.date(2003, 1, 1), datetime.date(2003, 12, 31))

    assert created is not None
    assert created.days == {"old": datetime.date(2003, 4, 18)}


async def test_an_account_ldap_dates_the_day_it_moved_without_a_correction_is_undated(read) -> None:
    created = people.accounts_created(*EVERY_DAY)

    assert created is not None
    assert created.days == {"new": datetime.date(2025, 3, 1), "old": datetime.date(2003, 4, 18)}
    # lost, dated the day LDAP moved, and none, not dated at all
    assert created.undated == 2


async def test_an_account_read_again_on_its_change_event_keeps_its_correction(read) -> None:
    await people.refresh_person("old")

    created = people.accounts_created(*EVERY_DAY)
    assert created is not None
    assert created.days["old"] == datetime.date(2003, 4, 18)


async def test_a_change_event_that_names_the_uid_in_another_case_keeps_the_correction(read) -> None:
    await people.refresh_person("OLD")

    created = people.accounts_created(*EVERY_DAY)
    assert created is not None
    assert created.days["old"] == datetime.date(2003, 4, 18)


async def test_without_the_corrections_read_the_day_ldap_moved_is_undated_rather_than_answered(
    running_app, monkeypatch
) -> None:
    ldap_at(monkeypatch, ACCOUNTS)
    await people.refresh()

    created = people.accounts_created(*EVERY_DAY)
    assert created is not None
    assert created.days == {"new": datetime.date(2025, 3, 1)}
    assert created.undated == 3


async def test_the_app_reads_the_corrections_as_it_starts(running_app, monkeypatch) -> None:
    uid, row = next(iter((await service.get_accounts_created()).items()))
    ldap_at(monkeypatch, {uid: {"createTimestamp": [MOVED]}})
    await people.refresh()

    created = people.accounts_created(*EVERY_DAY)
    assert created is not None
    assert created.days == {uid: ldap.day_of(row.stamp, uid)}
