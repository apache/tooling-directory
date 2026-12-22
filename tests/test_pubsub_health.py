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

"""What a listener's health says of a stream that has gone quiet (`app.pubsub.ListenerHealth.state`): read against a
clock the test moves, so that the silence is the one the test makes and not however long the suite has run."""

from __future__ import annotations

import datetime
import logging
import types

from app import pubsub


class _Clock:
    """The two clocks `app.pubsub` reads - the wall clock and the elapsed one - moved together by the test."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.now, datetime.UTC)

    def elapsed(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _listening(monkeypatch, clock: _Clock) -> pubsub.ListenerHealth:
    monkeypatch.setattr(pubsub, "_now", clock)
    monkeypatch.setattr(pubsub, "_elapsed", clock.elapsed)
    return pubsub.ListenerHealth()


def test_a_stream_quiet_past_the_threshold_reads_as_silent(monkeypatch) -> None:
    """asfpy reconnects underneath without telling the model, so the state is read against how long it has been
    since anything arrived."""
    clock = _Clock()
    health = _listening(monkeypatch, clock)
    health.arrived()

    clock.advance(pubsub._STREAM_SILENCE_SECONDS + 1)

    assert health.state == f"silent for {int(pubsub._STREAM_SILENCE_SECONDS + 1)} seconds"


def test_a_stream_quiet_up_to_the_threshold_reads_as_connected(monkeypatch) -> None:
    clock = _Clock()
    health = _listening(monkeypatch, clock)
    health.arrived()

    clock.advance(pubsub._STREAM_SILENCE_SECONDS - 1)

    assert health.state == "connected"


def test_a_listener_that_never_hears_anything_reads_as_silent(monkeypatch) -> None:
    clock = _Clock()
    health = _listening(monkeypatch, clock)
    health.connecting()

    clock.advance(20 * 60)

    assert health.state == "silent for 20 minutes"


def test_an_event_and_the_catch_up_it_started_are_listed_with_its_outcome(monkeypatch) -> None:
    clock = _Clock()
    health = _listening(monkeypatch, clock)

    health.heard("an event on roster")
    health.catching_up()
    health.caught_up(0.5)

    assert [(heard.at, heard.what, heard.outcome) for heard in health.recent()] == [
        (clock(), "an event on roster", "caught up in 0.50 s")
    ]


def test_a_failed_catch_up_or_handler_is_listed_without_its_error(monkeypatch) -> None:
    """The error can name a uid or an address: the log says what it was."""
    clock = _Clock()
    health = _listening(monkeypatch, clock)

    health.heard("an event on roster")
    health.catch_up_failed("no account for amy@example.org")
    clock.advance(1)
    health.heard("an event on ldap")
    health.handling_failed()
    clock.advance(1)
    health.heard("an event on ldap")
    health.handled_event()

    assert [heard.outcome for heard in health.recent()] == [
        "handled",
        "failed: the log says why",
        "catch-up failed: the log says why",
    ]


def test_the_list_keeps_the_last_ten_the_newest_first(monkeypatch) -> None:
    clock = _Clock()
    health = _listening(monkeypatch, clock)

    for n in range(12):
        health.heard(f"event {n}")
        clock.advance(1)

    assert [heard.what for heard in health.recent()] == [f"event {n}" for n in range(11, 1, -1)]


async def test_an_announcement_is_listed_and_logged_and_a_keepalive_is_neither(monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.pubsub")
    clock = _Clock()
    _listening(monkeypatch, clock)
    caught_up: list[bool] = []

    async def catch_up() -> None:
        caught_up.append(True)

    server = types.SimpleNamespace(url="https://pubsub.example", user="", passwd="")
    listener = pubsub.PubSubListener("test: roster", server, "roster", None, catch_up)  # type: ignore[arg-type]

    await listener._process_payload({"stillalive": 1})
    assert listener.health.recent() == []

    await listener._process_payload({"pubsub_path": "/roster"})

    assert caught_up == [True]
    assert [(heard.what, heard.outcome) for heard in listener.health.recent()] == [
        ("an event on roster", "caught up in 0.00 s")
    ]
    assert caplog.messages == ["test: roster pubsub: an event on /roster", "test: roster: caught up in 0.00 s"]
