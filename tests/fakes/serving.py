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

"""A service on loopback, for a client asked over HTTP: BAT core as the directory checks its JWTs (`BatCore`), a
fake of a service that answers from state a test sets (`Fake`), a plain request of one (`ask`), and a url that
nothing answers at (`nowhere`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import socket
from typing import TYPE_CHECKING, Any, Self

import aiohttp
import yarl
from aiohttp import web
from aiohttp.test_utils import TestServer
from asfauthz import service_identity
from asfauthz.service_identity import tokens
from werkzeug.exceptions import ServiceUnavailable

if TYPE_CHECKING:
    import pathlib
    from collections.abc import AsyncIterator, Awaitable, Callable

    from werkzeug.exceptions import HTTPException

    type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

REFUSED = "You need to be logged in to access this endpoint."
"""What a service's `/api` answers a request with no session, as text (`asfauthz.quart.api.answer_not_authorized`)."""


def nowhere() -> str:
    """A url on loopback that nothing answers at: a connection to it is refused."""
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{unused.getsockname()[1]}"


@contextlib.asynccontextmanager
async def _served(app: web.Application) -> AsyncIterator[str]:
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://127.0.0.1:{server.port}"
    finally:
        await server.close()


class BatCore:
    """BAT core, as the directory checks its JWTs: its keys, published on loopback where the directory reads them
    (`agenda.url`), and a JWT it signs for each request a test makes as BAT core (`bearer`). And the one route the
    directory asks it, a person's standing (`app.agenda.client`), from `standings`. Started and closed as a context
    manager."""

    def __init__(self, keys: pathlib.Path) -> None:
        self.url = ""
        self._ring = service_identity.KeyRing(keys, service_identity.AGENDA)
        self._stack = contextlib.AsyncExitStack()
        self.standings: dict[str, str] = {}
        """Where members.txt lists each uid; a uid not here is listed nowhere."""
        self.members_txt = True
        """Whether BAT holds members.txt: without it, the standing route answers 503."""
        self.presented: list[str | None] = []
        """Each standing request's `Authorization`, or None for one with none: the fake checks none."""

    def bearer(self, audience: str = service_identity.DIRECTORY) -> str:
        """The `Authorization` of one request as BAT core: a JWT is let in once."""
        return f"Bearer {service_identity.sign(self._ring, audience)}"

    async def __aenter__(self) -> Self:
        async def keys(_request: web.Request) -> web.Response:
            return json_answer(200, tokens.jwks(self._ring))

        async def standing(request: web.Request) -> web.Response:
            self.presented.append(request.headers.get("Authorization"))
            if not self.members_txt:
                return plain_answer(ServiceUnavailable("BAT holds no members.txt"))
            return json_answer(200, {"standing": self.standings.get(request.match_info["uid"])})

        app = web.Application()
        app.router.add_get(tokens.JWKS_PATH, keys)
        app.router.add_get("/api/people/{uid}/standing", standing)
        self.url = await self._stack.enter_async_context(_served(app))
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._stack.aclose()


@dataclasses.dataclass(frozen=True)
class Answer:
    """What a route answered one request: its status, its `Content-Type`, and its body - parsed, where it is
    JSON."""

    status: int
    type: str
    body: Any


async def ask(url: str, asked: str, authorization: str | None = None) -> Answer:
    """`asked` - `GET /api/...?q` - of the service at `url`, with a plain request rather
    than a client's, which would answer what it made of the answer; with `authorization` as its header, where
    given."""
    method, path = asked.split(" ", 1)
    headers = {"Accept": "application/json"} | ({} if authorization is None else {"Authorization": authorization})
    async with (
        aiohttp.ClientSession() as session,
        session.request(method, yarl.URL(url + path, encoded=True), headers=headers, allow_redirects=False) as answer,
    ):
        content_type = answer.headers.get("Content-Type", "")
        body = await answer.read()
    parsed = json.loads(body) if content_type.startswith("application/json") else body.decode("utf-8")
    return Answer(answer.status, content_type, parsed)


# --- fakes ----------------------------------------------------------------------------------------------


def json_answer(status: int, body: object) -> web.Response:
    """`body` as JSON, with the `Content-Type` a service's routes answer it with."""
    return web.Response(status=status, body=json.dumps(body).encode("utf-8"), content_type="application/json")


def plain_answer(error: HTTPException) -> web.Response:
    """`error` as a service's `/api` answers an `abort`: its status, and its name and description as text
    (`asfauthz.quart.api.answer_http_exception`)."""
    return web.Response(status=error.code or 500, text=str(error), content_type="text/plain", charset="utf-8")


class Fake:
    """A service on loopback that answers only the routes its subclass names (`routes`), from state a test sets.
    Any other path is 404, which a client reads as a route its service does not have. Started and closed as a context manager.

    Each route is named, and a test can make one route - or every route, for None - answer otherwise:
    `refuse`, `unavailable`, or any status and body (`answer`)."""

    def __init__(self) -> None:
        self.url = ""
        self.asked: list[str] = []
        """Each request's method and path, as it came."""
        self.reached: list[str | None] = []
        """The name of the route each request reached, or None for a path that is none of them."""
        self.presented: list[str | None] = []
        """Each request's `Authorization`, or None for one with none: the fake checks none."""
        self._instead: dict[str | None, Callable[[str], web.Response]] = {}
        self._stack = contextlib.AsyncExitStack()

    def routes(self) -> list[web.RouteDef]:
        raise NotImplementedError

    def unavailable_answer(self, route: str) -> web.Response:
        """What `route` answers with 503, in the route's own words."""
        raise NotImplementedError

    @property
    def route_names(self) -> set[str]:
        return {route.kwargs["name"] for route in self.routes()}

    async def __aenter__(self) -> Self:
        @web.middleware
        async def answer_instead(request: web.Request, handler: Handler) -> web.StreamResponse:
            resource = request.match_info.route.resource
            name = resource.name if resource is not None else None
            self.asked.append(f"{request.method} {request.raw_path}")
            self.reached.append(name)
            self.presented.append(request.headers.get("Authorization"))
            instead = self._instead.get(name, self._instead.get(None)) if name is not None else None
            return instead(name) if instead is not None else await handler(request)

        app = web.Application(middlewares=[answer_instead])
        app.router.add_routes(self.routes())
        self.url = await self._stack.enter_async_context(_served(app))
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._stack.aclose()

    def refuse(self, status: int = 403, route: str | None = None) -> None:
        """Answer `route`, or every route, as a service's `/api` answers a request it refuses."""
        self._instead[route] = lambda _route: web.Response(status=status, text=REFUSED)

    def unavailable(self, route: str | None = None) -> None:
        """Answer `route`, or every route, 503 with the route's own message."""
        self._instead[route] = self.unavailable_answer

    def answer(self, route: str | None, status: int, body: object) -> None:
        """Answer `route`, or every route, with `status` and `body` as JSON: a shape the route would not
        write, for a client's test of what it makes of one."""
        self._instead[route] = lambda _route: json_answer(status, body)


class SecretaryRecordsFake(Fake):
    """Secretary records on loopback, where the app asks it (`secretary_records.url`): every account's public name, from
    `public_names` (`app.secretary_records.client`)."""

    def __init__(self) -> None:
        super().__init__()
        self.public_names: dict[str, str] = {}
        """The public name iclas.txt gives each uid."""

    def routes(self) -> list[web.RouteDef]:
        return [web.get("/api/public-names", self._public_names, name="public-names")]

    def unavailable_answer(self, route: str) -> web.Response:
        del route  # it has one
        return plain_answer(ServiceUnavailable("iclas.txt cannot be read: FileNotFoundError"))

    async def _public_names(self, _request: web.Request) -> web.Response:
        return json_answer(200, {"public_names": self.public_names})
