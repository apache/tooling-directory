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

"""The alias table the directory reads from the roster and keeps (`app.alias_table`, apache/tooling-migration#82)."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from app import alias_table, aliases, config
from app.slugs import slugify_committee
from tests.fakes import aliases as fixture


def _with_an_office(name: str, office_id: str) -> dict[str, Any]:
    table = fixture.table()
    table["offices"][office_id] = name
    return table


def _kept() -> Any:
    return json.loads((config.get().base.state_dir_path / alias_table.KEPT).read_text("utf-8"))


@pytest.fixture
def unread(monkeypatch: pytest.MonkeyPatch) -> None:
    """No table in this process, as at a start: the module's own state, put back after the test."""
    monkeypatch.setattr(aliases, "_ALIASES", None)


async def test_the_directory_starts_with_the_roster_s_table_asked_with_no_credential_and_keeps_it(
    roster_fake, running_app
) -> None:
    """Read before serving, when the directory cannot yet serve the keys a credential is checked against."""
    assert "aliases" in roster_fake.reached
    asked = roster_fake.reached.index("aliases")
    assert roster_fake.presented[asked] is None
    assert slugify_committee("Responsible AI") == "rai"
    assert _kept() == fixture.table()


async def test_a_table_the_roster_answers_later_is_used_and_kept(roster_fake, running_app) -> None:
    roster_fake.answer("aliases", 200, _with_an_office("Office of Odd Names", "oddnames"))
    assert slugify_committee("Office of Odd Names") == "officeofoddnames"

    await alias_table.read_again()

    assert slugify_committee("Office of Odd Names") == "oddnames"
    assert _kept()["offices"]["oddnames"] == "Office of Odd Names"


async def test_a_roster_that_does_not_answer_leaves_the_table_in_use_and_the_one_kept(
    roster_fake, running_app, caplog
) -> None:
    roster_fake.unavailable("aliases")

    with caplog.at_level(logging.WARNING):
        await alias_table.read_again()

    assert slugify_committee("Responsible AI") == "rai"
    assert _kept() == fixture.table()
    assert "the alias table was not read again" in caplog.text


async def test_an_answer_that_is_not_the_table_changes_nothing(roster_fake, running_app) -> None:
    roster_fake.answer("aliases", 200, {"committees": {"rai": 7}})

    await alias_table.read_again()

    assert slugify_committee("Responsible AI") == "rai"
    assert _kept() == fixture.table()


async def test_a_start_with_no_roster_uses_the_table_kept(app, roster_fake, unread, caplog) -> None:
    roster_fake.unavailable("aliases")
    async with app.app_context():
        with caplog.at_level(logging.WARNING):
            await alias_table.read()

    assert slugify_committee("Responsible AI") == "rai"
    assert "the one kept last is in use" in caplog.text


async def test_a_start_with_no_roster_and_no_table_kept_does_not_start(app, roster_fake, unread) -> None:
    """Rather than give every body the slug of its name, `rai` among them."""
    roster_fake.unavailable("aliases")
    (config.get().base.state_dir_path / alias_table.KEPT).unlink()

    async with app.app_context():
        with pytest.raises(alias_table.NotKeptError, match="none is kept"):
            await alias_table.read()
    with pytest.raises(aliases.NotReadError):
        slugify_committee("Responsible AI")


async def test_a_kept_table_that_does_not_read_is_none(app, roster_fake, unread, caplog) -> None:
    roster_fake.unavailable("aliases")
    (config.get().base.state_dir_path / alias_table.KEPT).write_text("{not json", "utf-8")

    async with app.app_context():
        with caplog.at_level(logging.ERROR), pytest.raises(alias_table.NotKeptError):
            await alias_table.read()
    assert "does not read" in caplog.text


def test_what_was_folded_in_stays_when_another_table_is_used(app) -> None:
    """A rename committee-info.yaml records is not in the table, and the next table read does not unsay it."""
    aliases.fold_previous_names([("sourcelume", "Sourcelume", "Boyau")])
    try:
        aliases.use(_with_an_office("Office of Odd Names", "oddnames"))
        assert slugify_committee("Boyau") == "sourcelume"
        assert slugify_committee("Office of Odd Names") == "oddnames"
    finally:
        aliases.fold_previous_names([])
        aliases.use(fixture.table())
