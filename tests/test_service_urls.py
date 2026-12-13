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

"""Where BAT core and the roster answer (`ServiceConfig.url`), read through asfauthz
(`asfauthz.quart.service_settings.origin`), whose tests hold what a url may be: an origin and nothing more, and plain
http to a loopback address alone. These show that each section reads its url through it, and says which section's
url it refused."""

from __future__ import annotations

import pydantic
import pytest

from app import config

SECTIONS = ("agenda", "roster")


def _with(section: str, url: str) -> dict[str, dict[str, str]]:
    other = {"url": "https://other.example"}
    return {name: {"url": url} if name == section else other for name in SECTIONS}


@pytest.mark.parametrize("section", SECTIONS)
def test_a_url_is_kept_as_its_origin(section: str) -> None:
    loaded = config.AppConfig.model_validate(_with(section, "HTTP://127.0.0.1:08081/"))

    assert getattr(loaded, section).url == "http://127.0.0.1:8081"


@pytest.mark.parametrize("section", SECTIONS)
def test_a_url_that_is_not_an_origin_is_refused(section: str) -> None:
    with pytest.raises(pydantic.ValidationError, match=rf"{section}\.url"):
        config.AppConfig.model_validate(_with(section, "http://127.0.0.1:8081/api/roster"))


@pytest.mark.parametrize("section", SECTIONS)
def test_plain_http_is_refused_but_on_this_host(section: str) -> None:
    """Plain HTTP is for a loopback address alone, which no name is resolved to: a service run on this host, in
    tests and development. Not `localhost`, a name the resolver looks up, which can reach DNS."""
    with pytest.raises(pydantic.ValidationError, match="plain http"):
        config.AppConfig.model_validate(_with(section, "http://localhost:8081"))


def test_a_refused_url_is_not_repeated_in_the_error() -> None:
    """The configuration's error goes to the service's log, run.sh's included, and a url may hold a password: pydantic
    adds the value it refused to its error unless told not to."""
    with pytest.raises(pydantic.ValidationError, match=r"agenda\.url") as refused:
        config.AppConfig.model_validate(_with("agenda", "https://bat:hunter2@agenda.internal"))
    assert "hunter2" not in str(refused.value)
