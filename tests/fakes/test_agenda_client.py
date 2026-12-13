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

"""The directory's client of BAT core (`app.agenda.client`): a person's standing, asked over HTTP of BAT's fake."""

from __future__ import annotations

import pytest

from app.agenda import client as agenda


async def test_the_standing_is_where_members_txt_lists_the_person(app, bat) -> None:
    bat.standings["stacy75"] = "emeritus"

    async with app.app_context():
        assert await agenda.standing("stacy75") == "emeritus"
        # listed nowhere is an answer, and not an error
        assert await agenda.standing("jorn") is None


async def test_the_directory_presents_its_jwt(app, bat) -> None:
    async with app.app_context():
        await agenda.standing("stacy75")

    assert bat.presented and bat.presented[0] is not None and bat.presented[0].startswith("Bearer ")


async def test_a_uid_stays_one_segment_of_the_path(app, bat) -> None:
    bat.standings["a/b?c"] = "member"

    async with app.app_context():
        assert await agenda.standing("a/b?c") == "member"


async def test_without_members_txt_bat_cannot_say(app, bat) -> None:
    bat.members_txt = False

    async with app.app_context():
        with pytest.raises(agenda.UnavailableError):
            await agenda.standing("stacy75")


async def test_a_standing_the_route_does_not_write_is_not_believed(app, bat) -> None:
    bat.standings["stacy75"] = "president"

    async with app.app_context():
        with pytest.raises(agenda.UnavailableError):
            await agenda.standing("stacy75")
