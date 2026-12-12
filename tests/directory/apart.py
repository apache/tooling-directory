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

"""The directory (`app.webapp`), served in this process for a test in another one: what
`tests/directory/test_directory_apart.py` asks over HTTP. LDAP is in memory (`tests.fakes.ldap`), holding the
accounts and the service groups of the directory's cases (`tests.fakes.cases`), put in before the app is made.

    python -m tests.directory.apart <app_dir> <port>

`app_dir` holds the config.yaml the test wrote: where BAT core's keys and the roster's fake answer.

Two routes beside the directory's own, for the test to ask: `/test/ready` answers 200 once the directory has read
LDAP and its roles at its start, and `/test/roles/<uid>` the roles it then gives the uid.
"""

import asyncio
import signal
import sys

import pytest
import quart
from asfauthz.roles import Role
from hypercorn.asyncio import serve
from hypercorn.config import Config

from tests.fakes.cases import ACCOUNTS, MADE, put_groups
from tests.fakes.ldap import PROJECTS, Server, person_dn, stand_in


def _ldap() -> Server:
    server = Server()
    for uid, attributes in ACCOUNTS.items():
        made = {"createTimestamp": [MADE[uid]]} if uid in MADE else {}
        server.put(person_dn(uid), objectClass=["person"], uid=[uid], **attributes, **made)
    put_groups(server)
    server.put(f"cn=boyau,{PROJECTS}", objectClass=["groupOfNames"], cn=["boyau"], member=[person_dn("zed")])
    return server


def main(app_dir: str, port: int) -> None:
    stand_in(pytest.MonkeyPatch(), _ldap())
    from app import webapp
    from app.directory import people, roles

    read = asyncio.Event()
    refresh = roles.refresh

    async def refresh_and_say_so() -> None:
        await refresh()
        read.set()

    pytest.MonkeyPatch().setattr(roles, "refresh", refresh_and_say_so)
    app = webapp.create_app(app_dir=app_dir, test_environment=True)

    @app.get("/test/ready")
    async def ready() -> tuple[str, int]:
        # the roles and the accounts, which the app reads at once
        try:
            people.known()
        except people.NotReadError:
            return "reading", 503
        return ("read", 200) if read.is_set() else ("reading", 503)

    @app.get("/test/roles/<uid>")
    async def held(uid: str) -> quart.Response:
        return quart.jsonify(sorted(role.name for role in Role if roles.roles().holds(uid, role)))

    config = Config()
    config.bind = [f"127.0.0.1:{port}"]

    async def until_terminated() -> None:
        # SIGTERM ends the serving and the process as a normal exit does, so that coverage, which measures this
        # process as it measures the suite (`patch = ["subprocess"]`), writes what it measured
        terminated = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, terminated.set)
        await serve(app, config, shutdown_trigger=terminated.wait)  # pyright: ignore[reportArgumentType]

    asyncio.run(until_terminated())


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
