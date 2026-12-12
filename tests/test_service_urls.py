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

"""Where BAT core and the roster answer (`ServiceConfig.url`): an origin and nothing more, and plain http to a
loopback address alone - the directory reads each one's keys there, and only TLS proves who answers. The tests of
BAT's configuration that hold the same rules (apache/tooling-agenda `tests/test_service_http_config.py`)."""

from __future__ import annotations

import pydantic
import pytest

from app import config

SECTIONS = ("agenda", "roster")


def _with(section: str, url: str) -> dict[str, dict[str, str]]:
    other = {"url": "https://other.example"}
    return {name: {"url": url} if name == section else other for name in SECTIONS}


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("http://127.0.0.1:8081", "http://127.0.0.1:8081"),
        ("http://127.0.0.1:8081/", "http://127.0.0.1:8081"),
        ("HTTP://127.0.0.1:8081", "http://127.0.0.1:8081"),
        ("http://127.0.0.1:08081", "http://127.0.0.1:8081"),
        ("https://roster.internal", "https://roster.internal"),
        ("https://Roster.Internal:443", "https://roster.internal:443"),
        ("http://[::1]:8081", "http://[::1]:8081"),
        ("http://[0:0::1]:8081", "http://[::1]:8081"),
        ("http://127.0.0.2:8081", "http://127.0.0.2:8081"),
        ("https://10.0.0.5", "https://10.0.0.5"),
    ],
)
def test_a_url_is_kept_as_its_origin(url: str, kept: str) -> None:
    assert config.ServiceConfig(url=url).url == kept


@pytest.mark.parametrize(
    "url",
    [
        "127.0.0.1:8081",
        "ftp://127.0.0.1",
        "http://",
        "http://:8081",
        "http://bat:secret@127.0.0.1:8081",
        "http://bat@127.0.0.1:8081",
        "http://@127.0.0.1",
        "http://127.0.0.1:8081/api/roster",
        "http://127.0.0.1:8081?after=3",
        "http://127.0.0.1:8081#people",
        "http://127.0.0.1:",
        "http://127.0.0.1:0",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:port",
        "https://host:١٢",
        " http://127.0.0.1:8081",
        "http://127.0.0.1 :8081",
        "http://exa mple.com",
        "https://ho%73t",
        "https://bücher.example",
        "https://[fe80::1%25eth0]:8081",
        "http://[::1",
        "https://127.0.0.1;x=y",
        "https://roster.internal.",
        "https://-roster.internal",
        "https://127.0.0.256",
    ],
)
@pytest.mark.parametrize("section", SECTIONS)
def test_a_url_that_is_not_an_origin_is_refused(url: str, section: str) -> None:
    with pytest.raises(pydantic.ValidationError, match=rf"{section}\.url"):
        config.AppConfig.model_validate(_with(section, url))


@pytest.mark.parametrize(
    "url",
    [
        "http://roster.internal",
        "http://roster.apache.org:8081",
        "http://10.0.0.5:8081",
        "http://[2001:db8::1]",
        "http://localhost:8081",
    ],
)
@pytest.mark.parametrize("section", SECTIONS)
def test_plain_http_is_refused_but_on_this_host(url: str, section: str) -> None:
    """Plain HTTP is for a loopback address alone, which no name is resolved to: a service run on this host, in
    tests and development. Not `localhost`, a name the resolver looks up, which can reach DNS."""
    with pytest.raises(pydantic.ValidationError, match="plain http"):
        config.AppConfig.model_validate(_with(section, url))
