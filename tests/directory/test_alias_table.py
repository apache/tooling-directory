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


async def test_the_directory_starts_with_the_roster_s_table_asked_with_no_credential(roster_fake, running_app) -> None:
    """Read before serving, when the directory cannot yet serve the keys a credential is checked against."""
    assert "aliases" in roster_fake.reached
    asked = roster_fake.reached.index("aliases")
    assert roster_fake.presented[asked] is None
    assert slugify_committee("Responsible AI") == "rai"


async def test_a_start_with_no_roster_and_no_table_kept_stops_the_app(app, roster_fake, unread) -> None:
    """The start itself fails, rather than an error logged beside an app that serves."""
    roster_fake.unavailable("aliases")
    (config.get().base.state_dir_path / alias_table.KEPT).unlink()

    with pytest.raises(alias_table.NotKeptError):
        await app.startup()


def test_the_table_is_read_again_every_hour() -> None:
    from app import tasks

    assert [
        (task.name, task.cron_expression) for task in tasks.TASKS._tasks if task.name == "read_the_alias_table_again"
    ] == [("read_the_alias_table_again", "20 * * * *")]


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


async def test_a_table_that_cannot_be_kept_is_in_use_and_the_one_kept_before_stays(
    roster_fake, running_app, monkeypatch, caplog
) -> None:
    roster_fake.answer("aliases", 200, _with_an_office("Office of Odd Names", "oddnames"))

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(alias_table.os, "replace", full)
    with caplog.at_level(logging.ERROR):
        await alias_table.read_again()

    assert slugify_committee("Office of Odd Names") == "oddnames"
    assert _kept() == fixture.table()
    assert not (config.get().base.state_dir_path / f".{alias_table.KEPT}.new").exists()
    assert "is in use, and not kept" in caplog.text


async def test_an_empty_table_is_neither_used_nor_kept(roster_fake, running_app, caplog) -> None:
    """The table's shape with no entry in it would give `rai` the slug of its name, and keep doing so."""
    roster_fake.answer("aliases", 200, {"committees": {}, "offices": {}, "tlps": {}})

    with caplog.at_level(logging.WARNING):
        await alias_table.read_again()

    assert slugify_committee("Responsible AI") == "rai"
    assert _kept() == fixture.table()
    assert "no entry in it" in caplog.text


async def test_a_start_the_roster_answers_400_uses_the_table_kept(app, roster_fake, unread) -> None:
    roster_fake.answer("aliases", 400, {"error": "a proxy's"})
    async with app.app_context():
        await alias_table.read()

    assert slugify_committee("Responsible AI") == "rai"
