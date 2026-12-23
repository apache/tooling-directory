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

"""What the directory's daily check found: LDAP compared with the roster, and what does not hold together
in LDAP. See docs/directory.md.

The Secretary's and an admin's, as the server status page is.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pydantic_core
from asfauthz.quart.access import require_role
from asfauthz.quart.api import API, as_written, callable_only_by, to_the_end
from asfauthz.roles import Role
from asfauthz.service_identity import AGENDA

from app import config, directory, read_only
from app.directory import drift
from app.directory.status import document as directory_status_document

if TYPE_CHECKING:
    import quart


@API.route("/directory/comparison", methods=["GET"])
@require_role(Role.SECRETARY, Role.ADMIN, to="read the directory's comparison with the roster")
async def directory_comparison() -> tuple[dict[str, Any], int]:
    """The last daily comparison of LDAP with the roster (`app.directory.drift`): when it ran, and each
    difference it found, the group's dn first. `checked_at` is null where it has not run since BAT
    started; `failed_at` and `failure` say when and why one since then could not run, so that the last
    answer is not read as current; and `configured` is false where there is no LDAP to compare at all."""
    last, failed = drift.last_drift(), drift.last_failure()
    return {
        "configured": config.get().is_ldap_configured(),
        "checked_at": last.checked_at.isoformat() if last is not None else None,
        "differences": last.differences if last is not None else [],
        "failed_at": failed.at.isoformat() if failed is not None else None,
        "failure": failed.why if failed is not None else None,
    }, 200


@API.route("/directory/status", methods=["GET"])
@require_role(Role.ADMIN, to="read the directory's status", callers=(AGENDA,))
async def directory_status() -> quart.Response:
    """What the directory says of itself on BAT's server status page (`app.directory.status`), as BAT's client of
    the directory reads it (`Status`, apache/tooling-agenda `app/directory/client.py`): its place in the roster's
    changes, why it applies none where it has nowhere to write, the newest unsettled changes somebody else made, and
    its last comparison with the roster. An admin, and BAT core."""
    return as_written(pydantic_core.to_jsonable_python(await directory_status_document()))


@API.route("/directory/consistency", methods=["GET"])
@require_role(Role.SECRETARY, Role.ADMIN, to="read what does not hold together in LDAP")
async def directory_consistency() -> tuple[dict[str, Any], int]:
    """What the daily run found in LDAP that does not hold together (`app.directory.consistency`): project
    groups with no body, the committers group against the groups and the accounts, and banned or closed
    accounts. `report` is null where it has not run since BAT started; `failed_at` and `failure` say
    when and why one since then could not, as for the comparison; `configured` is false without LDAP."""
    last, failed = drift.last_report(), drift.last_report_failure()
    return {
        "configured": config.get().is_ldap_configured(),
        "report": last.as_dict() if last is not None else None,
        "failed_at": failed.at.isoformat() if failed is not None else None,
        "failure": failed.why if failed is not None else None,
    }, 200


@API.route("/directory/refresh", methods=["POST"])
# a reading, which writes nothing the switch does not hold (the audit's rows): BAT's digest asks it while read-only too
@read_only.let_through
@callable_only_by(AGENDA)
async def directory_refresh() -> quart.Response:
    """Read every account and every group the directory writes again now, and answer `null` once the reading is
    over (`client.refresh`). BAT core alone, by the JWT it signs: its reporting digest sends at 00:00 UTC and
    needs a reading begun after the end of the day before. A reading that fails is logged and leaves the last in
    place, so the answer is the same: `AccountsCreated.as_of` says which reading an answer comes from. A
    reading goes on to its end where the request goes away (`to_the_end`)."""
    await to_the_end(directory.reread())
    return as_written(None)
