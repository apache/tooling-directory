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

import pathlib

import pytest

from app import config

_URLS = "agenda:\n  url: https://agenda.example\nroster:\n  url: https://roster.example\n"
"""What a configuration cannot leave out: where BAT core and the roster answer."""


def test_an_empty_config_file_is_refused_for_the_urls_it_cannot_leave_out(tmp_path: pathlib.Path):
    path = tmp_path / "config.yaml"
    path.write_text("")

    with pytest.raises(ValueError, match=r"(?s)agenda.*roster"):
        config.load_app_config(path)


def test_the_urls_alone_are_every_default_besides(tmp_path: pathlib.Path):
    path = tmp_path / "config.yaml"
    path.write_text(_URLS)

    loaded = config.load_app_config(path)

    assert loaded.base.state_dir == "./state"
    assert (loaded.ldap, loaded.pubsub, loaded.roster.of_record) == (None, None, False)


def test_no_smtp_block_means_no_mail(tmp_path: pathlib.Path):
    path = tmp_path / "config.yaml"
    path.write_text("base:\n  dev_mode: true\n" + _URLS)

    loaded = config.load_app_config(path)

    assert loaded.smtp is None
    assert not loaded.is_smtp_configured()


def test_a_missing_config_file_is_an_error(tmp_path: pathlib.Path):
    with pytest.raises(RuntimeError, match="does not exist"):
        config.load_app_config(tmp_path / "absent.yaml")


def test_the_example_config_loads():
    loaded = config.load_app_config(pathlib.Path(__file__).parent.parent / "config.yaml.example")

    assert loaded.base.dev_mode is True
    assert loaded.smtp is None


def test_bat_is_linked_at_its_public_url_only_over_https():
    """Where readers reach BAT, apart from where the directory asks it, which may be a loopback address."""
    assert config.AgendaConfig(url="http://127.0.0.1:8080").public_url is None
    # `public_url:` with nothing after it, which YAML reads as null
    assert config.AgendaConfig(url="http://127.0.0.1:8080", public_url=None).public_url is None
    assert config.AgendaConfig(url="http://127.0.0.1:8080", public_url="https://agenda.apache.org/").public_url == (
        "https://agenda.apache.org"
    )
    for refused in ("http://127.0.0.1:8080", "https://agenda.apache.org/users"):
        with pytest.raises(ValueError):
            config.AgendaConfig(url="http://127.0.0.1:8080", public_url=refused)
    with pytest.raises(ValueError, match="not https: the directory's pages"):
        config.AgendaConfig(url="http://127.0.0.1:8080", public_url="http://agenda.apache.org")
