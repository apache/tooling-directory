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

"""The people pages: the committer search, and one person's page. Anyone signed in reads both, as Whimsy's committer
search and person page let any committer: a uid, a public name, the addresses an account has and the groups it is
in are what any account can already read in LDAP (AGENTS.md). A person's standing comes from BAT core, which reads
members.txt until Secretary records answers it (`app.agenda.client`); their legal name and members.txt's addresses
stay on their BAT profile, which the page links to for them and the Secretaries."""

from __future__ import annotations

import asyncio
import logging
from typing import Final

import bonsai
import quart

from app import access, config
from app.agenda import client as agenda
from app.directory import people
from app.models.role import Role

from . import CLIENT

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


@CLIENT.route("/people")
async def people_search() -> str:
    await access.user_or_abort()
    return await quart.render_template("people.html", svelte_page="people")


@CLIENT.route("/people/<uid>")
async def person(uid: str) -> str | tuple[str, int]:
    reader = await access.user_or_abort()
    try:
        found = people.find(uid)
    except people.NotReadError:
        return await quart.render_template("person.html", uid=uid, not_read=True), 503
    if found is None:
        quart.abort(404)

    # asked together: each may wait for its own timeout, and the page for the longer of the two, not their sum
    asked_groups, asked_standing = await asyncio.gather(
        people.groups_of(found.uid), agenda.standing(found.uid), return_exceptions=True
    )

    groups: people.Groups | None = None
    if isinstance(asked_groups, (bonsai.LDAPError, OSError)):
        # the uid and why, never a name: the application log names no person's name or address (AGENTS.md)
        _LOGGER.error("directory: cannot read the groups of %s for their page: %s", found.uid, asked_groups)
    elif isinstance(asked_groups, BaseException):
        raise asked_groups
    else:
        groups = asked_groups

    standing: agenda.Standing | None = None
    standing_known = True
    if isinstance(asked_standing, (agenda.UnavailableError, agenda.RefusedError)):
        standing_known = False
        _LOGGER.warning("directory: BAT cannot say the standing of %s: %s", found.uid, asked_standing)
    elif isinstance(asked_standing, BaseException):
        raise asked_standing
    else:
        standing = asked_standing

    public = config.get().agenda.public_url
    own_record = reader.uid == found.uid or reader.has_role(Role.SECRETARY)
    return await quart.render_template(
        "person.html",
        uid=found.uid,
        person=found,
        groups=groups,
        standing=standing,
        standing_known=standing_known,
        bat_profile=f"{public}/users/{found.uid}" if public and own_record else None,
        own=reader.uid == found.uid,
    )
