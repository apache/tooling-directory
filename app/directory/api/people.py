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

"""Who a uid is, as the directory reads LDAP. See docs/directory.md.

One account, and the groups it is in, are open to anyone signed in: a name and the addresses an account has are
what any account can already read in LDAP, and BAT's person page asks them with the reader's session. So is the
search, which answers uids and public names and nothing else - the committer search Whimsy gives every committer.
Every account at once, and the accounts made in a period, are the Secretary's and an admin's of those signed in
(AGENTS.md): BAT asks them with its JWT, through its client of the directory (apache/tooling-agenda
`app/directory/client.py`).
"""

from __future__ import annotations

import datetime
import logging
from typing import Any, Final

import bonsai
import quart
from asfauthz.quart.access import require_role
from asfauthz.quart.api import API, as_written, callable_by
from asfauthz.roles import Role
from asfauthz.service_identity import AGENDA, ROSTER

from app.directory import people

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


@API.route("/directory/people", methods=["GET"])
@require_role(Role.SECRETARY, Role.ADMIN, to="read every account", callers=(AGENDA, ROSTER))
async def directory_people() -> tuple[Any, int]:
    """Every account the directory knows: `[{uid, name, mail}]`, by uid. 503 until it has read LDAP."""
    try:
        known = people.known()
    except people.NotReadError as ex:
        return {"error": str(ex)}, 503
    return [known[uid].as_dict() for uid in sorted(known)], 200


@API.route("/directory/accounts-created", methods=["GET"])
@require_role(Role.SECRETARY, Role.ADMIN, to="read the accounts LDAP made", callers=(AGENDA,))
async def directory_accounts_created() -> quart.Response:
    """The accounts LDAP created from `?since=` to `?until=` (`YYYY-MM-DD`, both days included; either left out
    is no bound), as the directory's last reading of every account has them (`people.accounts_created`):
    `{days: {uid: day}, undated, as_of}`, or null where the directory cannot say who arrived. Anyone signed in:
    the day an account was made is not personal - Whimsy publishes it. 400 for a day that is not one, or
    `since` after `until`; 503 until the directory has read LDAP. Not under `/people/`, where it would be the
    route of an account named `accounts-created`."""
    try:
        since = _day(quart.request.args.get("since"), datetime.date.min)
        until = _day(quart.request.args.get("until"), datetime.date.max)
        created = people.accounts_created(since, until)
    except people.NotReadError as ex:
        return as_written({"error": str(ex)}, 503)
    except ValueError as ex:
        return as_written({"error": str(ex)}, 400)
    if created is None:
        return as_written(None, 200)
    days = {uid: day.isoformat() for uid, day in created.days.items()}
    return as_written({"days": days, "undated": created.undated, "as_of": created.as_of.isoformat()}, 200)


def _day(text: str | None, unbounded: datetime.date) -> datetime.date:
    """`text` as a day, written `YYYY-MM-DD` and nothing else `date.fromisoformat` reads; `unbounded` for none."""
    if text is None:
        return unbounded
    day = datetime.date.fromisoformat(text)
    if day.isoformat() != text:
        raise ValueError(f"{text!r} is not a day, YYYY-MM-DD")
    return day


@API.route("/directory/search", methods=["GET"])
async def directory_search() -> tuple[Any, int]:
    """The accounts whose uid or public name holds `?q=`: `[{uid, name}]`, at most `people.SEARCHED_AT_ONCE`, in
    the order `people.search` ranks them; none for fewer than two letters. Anyone signed in: a uid and a public
    name are what anybody finds in Whimsy's committer search, and no address is answered. 503 until the
    directory has read LDAP."""
    try:
        found = people.search(quart.request.args.get("q", ""))
    except people.NotReadError as ex:
        return {"error": str(ex)}, 503
    return [{"uid": person.uid, "name": person.name} for person in found], 200


@API.route("/directory/people/<uid>", methods=["GET"])
@callable_by(AGENDA, ROSTER)
async def directory_person(uid: str) -> tuple[dict[str, Any], int]:
    """One account: `{uid, name, mail}`. 404 where there is none, 503 until the directory has read LDAP."""
    try:
        person = people.find(uid)
    except people.NotReadError as ex:
        return {"error": str(ex)}, 503
    if person is None:
        return {"error": f"no account {uid}"}, 404
    return person.as_dict(), 200


@API.route("/directory/people/<uid>/groups", methods=["GET"])
async def directory_person_groups(uid: str) -> tuple[dict[str, Any], int]:
    """The LDAP groups one account is in, read from LDAP as asked with BAT's own credentials: `{uid, projects:
    [{cn, owner}], services: [cn]}`. Every project group with the account as a member or an owner, and of the
    service groups only cn=board and cn=pmc-chairs, the two the roster decides (`people.ROSTER_SERVICES`);
    the rest are not answered, since nothing else in BAT serves them to a reader. Anyone signed in. 404
    where there is no account, 503 until the directory has read LDAP or while LDAP cannot be read."""
    try:
        person = people.find(uid)
    except people.NotReadError as ex:
        return {"error": str(ex)}, 503
    if person is None:
        return {"error": f"no account {uid}"}, 404
    try:
        groups = await people.groups_of(person.uid)
    except (bonsai.LDAPError, OSError) as ex:
        _LOGGER.error("directory: cannot read the groups of %s: %s", person.uid, ex)
        return {"error": "LDAP cannot be read just now"}, 503
    return groups.as_dict(), 200
