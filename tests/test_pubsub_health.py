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
