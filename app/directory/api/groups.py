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

"""Who is in a group, as the directory reads LDAP: a project group, and the service groups BAT core seats its
directors and its admins from. See docs/directory.md."""

from __future__ import annotations

from typing import Any

from asfauthz.quart.access import require_role
from asfauthz.quart.api import API, callable_only_by
from asfauthz.quart.service_callers import service_caller
from asfauthz.quart.service_http import UnavailableError
from asfauthz.roles import Role
from asfauthz.service_identity import AGENDA, ROSTER, SECRETARY_RECORDS

from app.directory import people


@API.route("/directory/projects/<cn>/members", methods=["GET"])
@require_role(Role.SECRETARY, Role.ADMIN, to="read a project group", callers=(AGENDA,))
async def directory_project_members(cn: str) -> tuple[Any, int]:
    """The uids in a project group, a podling's included, as LDAP holds them: `[uid]`. The Secretary's and an
    admin's of those signed in, and BAT core's, whose `/api/project/<cn>/members` asks it. 404 where there is no such
    group, 503 without LDAP or while LDAP cannot be read."""
    try:
        members = await people.project_members(cn)
    except UnavailableError as ex:
        return {"error": str(ex)}, 503
    if members is None:
        return {"error": f"no project group {cn}"}, 404
    return list(members), 200


_ADMINS_ONLY = {ROSTER: "the roster", SECRETARY_RECORDS: "Secretary records"}
"""The services that read the admin groups and no other, by what a refusal calls them."""


@API.route("/directory/groups/<cn>/members", methods=["GET"])
@callable_only_by(AGENDA, ROSTER, SECRETARY_RECORDS)
async def directory_service_group_members(cn: str) -> tuple[Any, int]:
    """The uids in one of the service groups BAT core seats its directors and admins from
    (`people.ASKED_SERVICES`): `[uid]`. BAT core, and the roster where it runs on its own and Secretary records
    for their admins alone - `cn=infrastructure-root` and `cn=tooling` (apache/tooling-agenda#1282) - each by the
    JWT it signs: no reader is served these groups. 400 for any other group, 403 for the roster or Secretary
    records asking for another of them, 503 without LDAP, without the group, or while LDAP cannot be read."""
    if (reader := _ADMINS_ONLY.get(service_caller() or "")) is not None and cn not in people.ADMIN_GROUPS:
        return {"error": f"{reader} reads its admins alone: {', '.join(people.ADMIN_GROUPS)}"}, 403
    try:
        members = await people.group_members(cn)
    except ValueError as ex:
        return {"error": str(ex)}, 400
    except UnavailableError as ex:
        return {"error": str(ex)}, 503
    return list(members), 200
