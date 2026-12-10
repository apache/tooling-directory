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

"""The daily comparison of LDAP with the roster: what the groups the directory writes should hold, and
do not.

LDAP's change events tell the directory about a change somebody else made (`audit`), but an event can
be missed, and a change made while BAT was down is never announced at all. This finds what they hid.
It reports and changes nothing: a difference has a cause, and until somebody knows it, writing over
the change could take back something that was right.

It asks only what the directory's own writes promise. A project group's owners are the PMC; its
members include the PMC and, where the roster tracks them, the committers. A member the roster does
not know is not reported: one leaving the PMC stays a member as a committer, and the record of
committers is younger than the groups. cn=pmc-chairs is the chairs of the current PMCs, and cn=board
the directors, where the record has a board.

After it, in the same run, it asks what LDAP says of itself that does not hold together
(`consistency`), and keeps that answer beside this one.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
from typing import TYPE_CHECKING, Final

from app.directory import audit, consistency, dns
from app.roster import client as roster_client
from app.roster.client import VACANT, Kind

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.roster.client import Body

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Drift:
    checked_at: datetime.datetime
    differences: list[str]
    """One line per difference, the group's dn first."""

    @property
    def none(self) -> bool:
        return not self.differences


@dataclasses.dataclass(frozen=True)
class Failure:
    at: datetime.datetime
    why: str


@dataclasses.dataclass
class _Status:
    last: Drift | None = None
    failed: Failure | None = None
    """The comparison that failed since `last` ran, so that `last` is not read as current."""
    report: consistency.Report | None = None
    """What LDAP says of itself that does not hold together, read with the comparison."""
    report_failed: Failure | None = None


_STATUS: Final = _Status()


def last_drift() -> Drift | None:
    return _STATUS.last


def last_failure() -> Failure | None:
    return _STATUS.failed


def last_report() -> consistency.Report | None:
    return _STATUS.report


def last_report_failure() -> Failure | None:
    return _STATUS.report_failed


def _uids(uids: set[str] | frozenset[str]) -> str:
    return ", ".join(sorted(uids))


def _project(dn: str, body: Body, group: audit.Group | None) -> list[str]:
    if group is None:
        return [f"{dn}: no such group, for the PMC of {body.name}"]
    pmc = set(body.members())
    lines = []
    if missing := pmc - group.owners:
        lines.append(f"{dn}: on the PMC and not an owner: {_uids(missing)}")
    if extra := group.owners - pmc:
        lines.append(f"{dn}: an owner and not on the PMC: {_uids(extra)}")
    committers = {m.uid for m in body.committers or [] if m.current}
    if missing := (pmc | committers) - group.members:
        lines.append(f"{dn}: on the PMC or a committer and not a member: {_uids(missing)}")
    return lines


def _service(dn: str, expected: set[str], group: audit.Group | None) -> list[str]:
    if group is None:
        return [f"{dn}: no such group"]
    lines = []
    if missing := expected - group.members:
        lines.append(f"{dn}: missing {_uids(missing)}")
    if extra := group.members - expected:
        lines.append(f"{dn}: should not hold {_uids(extra)}")
    return lines


def differences(bodies: Mapping[str, Body], groups: Mapping[str, audit.Group]) -> list[str]:
    """What the groups hold that the record does not say, and the reverse."""
    lines: list[str] = []
    pmcs = [body for body in bodies.values() if body.kind == Kind.PMC and body.current]
    for body in sorted(pmcs, key=lambda body: body.name):
        candidates = dns.project_dns(body)
        dn = next((dn for dn in candidates if dn in groups), candidates[0])
        lines += _project(dn, body, groups.get(dn))

    chairs = {body.chair for body in pmcs if body.chair not in (None, VACANT)}
    dn = audit.dn_of_service("pmc-chairs")
    lines += _service(dn, {chair for chair in chairs if chair is not None}, groups.get(dn))

    board = next((body for body in bodies.values() if body.kind == Kind.BOARD and body.current), None)
    if board is not None:
        dn = audit.dn_of_service("board")
        lines += _service(dn, set(board.members()), groups.get(dn))
    return lines


async def compare() -> Drift:
    """Compare LDAP with the roster now, and keep the answer for the server status page - or, where it
    cannot be had, when and why, beside the last answer it did have."""
    try:
        bodies = {body.id: body for body in await roster_client.record()}
        drift = Drift(datetime.datetime.now(datetime.UTC), differences(bodies, await audit.read_owned()))
    except Exception as ex:
        failed = Failure(datetime.datetime.now(datetime.UTC), f"{type(ex).__name__}: {ex}")
        # the check within LDAP runs after the comparison, so it did not run either
        _STATUS.failed = failed
        _STATUS.report_failed = Failure(failed.at, f"the comparison before it failed, {failed.why}")
        raise
    _STATUS.last, _STATUS.failed = drift, None
    if not drift.none:
        _LOGGER.warning("directory: LDAP differs from the roster in %d places", len(drift.differences))
    await _consistency(bodies)
    return drift


async def _consistency(bodies: Mapping[str, Body]) -> None:
    """Read LDAP for what does not hold together in it (`consistency`), and keep the answer beside the
    comparison's - or when and why it could not be had. It is not a condition of the comparison, which
    has its answer already."""
    try:
        try:
            register = await roster_client.podlings()
        except roster_client.UnavailableError as ex:
            raise LookupError("the Incubator's podlings could not be read") from ex
        report = consistency.report(bodies, register, await consistency.read())
    except Exception as ex:
        _LOGGER.exception("directory: could not check LDAP's consistency")
        _STATUS.report_failed = Failure(datetime.datetime.now(datetime.UTC), f"{type(ex).__name__}: {ex}")
        return
    _STATUS.report, _STATUS.report_failed = report, None
