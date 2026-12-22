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

"""The one world every reading of the app is taken in: the fixture, a fixed clock, and the same readers.

Everything here is a pin rather than a normalisation - something that would vary between two runs,
fixed before it can, so that nothing the app says has to be rewritten after it said it. What cannot be
pinned is in `normalise.py`, each with the reason.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import importlib
import importlib.util
import os
import pathlib
import sys
from typing import Any

import time_machine

NOW = datetime.datetime(2025, 4, 1, 12, 0, tzinfo=datetime.UTC)
"""The wall clock, for everything that reads it."""

HASH_SEED = "0"
"""What `PYTHONHASHSEED` must be. A set of strings iterates in an order the hash seed decides, which is
drawn at random for each process unless the environment fixes it - and a set serialised as it iterates
would then be another answer on every run."""

PYTHON_VERSION = "3.x"
"""What the server status page says the interpreter is: the record is of the app, and two runs of the
same commit on two machines, or on one machine a patch release apart, must record the same thing."""

SERVICE_KEY_SEED = bytes(range(32))
"""The seed of the directory's signing key. The ring makes a key at random where its directory holds none
(`asfauthz.service_identity.keys`), and every recording starts from an empty state directory, so
`/.well-known/jwks.json` would otherwise publish another key on every run."""

VERSION = "v0.0.0.dev0-snapshot"
COMMIT = "0000000"
"""What the build says it is (`app.version`). Read from git, so it is another answer on every commit."""

STATIC_ASSETS = pathlib.Path(__file__).resolve().parent / "static-assets"
"""A built bundle's stand-in: a manifest and the files it names, so that a page links the same names
whether or not `make build` has run in the checkout - a build names its bundles by content hash."""


@dataclasses.dataclass(frozen=True)
class Reader:
    """Somebody reading the app, as the session OAuth would give them, and the roles the test login grants."""

    name: str
    uid: str | None
    pmcs: tuple[str, ...] = ()
    """The session's committees, as LDAP would give them to OAuth."""
    roles: tuple[str, ...] = ()
    """What the test login grants the session (`/e2e/login/<uid>?roles=`): the roles the reader holds wherever the
    app's configuration says they hold them too, and wherever it does not."""
    is_member: bool = True
    is_root: bool = False


READERS: tuple[Reader, ...] = (
    Reader("anonymous", None),
    # signed in, and holding no role here
    Reader("signed-in", "dan"),
    # the Secretary
    Reader("secretary", "ada", roles=("secretary",)),
    # an admin, and on the Tooling PMC by the session
    Reader("admin", "eve", pmcs=("tooling",), roles=("admin",)),
    # infrastructure root and nothing else - not a member, on no committee - so that what `isRoot` alone
    # opens is answered to somebody
    Reader("root", "rootonly", is_member=False, is_root=True),
)


@dataclasses.dataclass
class Clients:
    """A test client per reader, every one signed in before any of them reads anything."""

    app: Any
    by_reader: dict[str, Any]
    signed_in: dict[str, tuple[Any, ...]] = dataclasses.field(default_factory=dict)
    """What each reader was when signed in: the session's flags, and the roles the test login granted it."""


ACCOUNTS: dict[str, dict[str, list[str]]] = {
    "dan": {"cn": ["Dan Reader"], "mail": ["dan@apache.org"], "createTimestamp": ["20240115093000Z"]},
    "ada": {"cn": ["Ada Secretary"], "mail": ["ada@apache.org", "ada@example.net"]},
    "eve": {"cn": ["Eve Admin"], "createTimestamp": ["20250301120000Z"]},
    "rootonly": {"cn": ["Root Only"]},
    "bea": {"cn": ["Bea Chair"], "mail": ["bea@apache.org"], "createTimestamp": ["20090519000000Z"]},
}
"""Who LDAP holds: the readers with an account, and Arbustum's chair. A name and an address beside the one at
apache.org, or none; made a year before `NOW`, a month before it, on the day LDAP gives accounts it did not make
then, or with no date."""

GROUPS: dict[tuple[str, str], tuple[list[str], list[str]]] = {
    ("services", "tooling"): (["eve"], []),
    ("services", "infrastructure-root"): (["rootonly"], []),
    ("services", "board"): (["bea", "dan"], []),
    ("services", "pmc-chairs"): (["bea"], []),
    ("project", "arbustum"): (["bea", "dan"], ["bea"]),
}
"""The groups LDAP holds, by where and name, each as its members and owners: eve is an admin by `cn=tooling`
(`app.directory.roles`), and Arbustum's group holds what the roster says of it."""

ARBUSTUM: dict[str, Any] = {
    "id": "arbustum",
    "kind": "pmc",
    "name": "Arbustum",
    "chair": "bea",
    "pmc": [{"uid": "bea"}],
    "committers": [{"uid": "dan"}],
}
"""The one PMC of the record."""


def put_the_world_in_ldap(monkeypatch: Any) -> None:
    """LDAP, in memory, holding `ACCOUNTS` and `GROUPS` (`tests.fakes.ldap`)."""
    from tests.fakes.cases import ldap_at
    from tests.fakes.ldap import PROJECTS, SERVICES, person_dn

    server = ldap_at(monkeypatch, ACCOUNTS)
    for (where, cn), (members, owners) in GROUPS.items():
        owned = {"owner": [person_dn(uid) for uid in owners]} if owners else {}
        server.put(
            f"cn={cn},{SERVICES if where == 'services' else PROJECTS}",
            objectClass=["groupOfNames"],
            cn=[cn],
            member=[person_dn(uid) for uid in members],
            **owned,
        )


def serve_the_roster(roster: Any) -> None:
    """The roster, as the directory asks it over HTTP (`tests.fakes.roster`): Arbustum and the board in the record, ada
    in the Secretary's office, and one change in its log. ada is the Secretary by the office
    (`app.directory.roles`)."""
    roster.body(ARBUSTUM)
    roster.body({"id": "board", "kind": "board", "name": "Board of Directors", "pmc": [{"uid": "bea"}, {"uid": "dan"}]})
    roster.lists(ARBUSTUM, {"id": "secretary", "kind": "executive-office", "name": "Secretary", "holder": "ada"})
    roster.change(
        body_id="arbustum", body_kind="pmc", body_name="Arbustum", change="committer-joined", uid="dan", source="api"
    )


async def the_first_reading(app: Any) -> None:
    """The directory's first reading of LDAP and of the roles, which the app starts once it serves (`app.tasks`),
    finished before anything is recorded: run beside the requests, it would answer some of them and not others."""
    for task in asyncio.all_tasks():
        if task.get_name() == f"READ:{app.app_id}":
            await task


async def _session(app: Any, client: Any) -> Any:
    async with client.session_transaction() as session:
        stored = session.get(app.app_id) or {}
        return {key: stored.get(key) for key in ("uid", "isMember", "isChair", "isRoot", "pmcs", "metadata")}


async def sign_in_as(app: Any, client: Any, reader: Reader) -> None:
    """The test login for `reader`, switched on for the one request where the run has it off - the readers
    are read as production answers them, which has no test login."""
    was = os.environ.get("DIRECTORY_E2E")
    os.environ["DIRECTORY_E2E"] = "1"
    try:
        response = await client.get(f"/e2e/login/{reader.uid}?roles={','.join(reader.roles)}")
    finally:
        if was is None:
            del os.environ["DIRECTORY_E2E"]
    assert response.status_code in (200, 302), f"test login of {reader.uid}: {response.status_code}"
    # the test login says everyone is a member and nobody is root or on a committee: say what OAuth would
    async with client.session_transaction() as session:
        stored = dict(session[app.app_id])
        stored.update(isMember=reader.is_member, isRoot=reader.is_root, pmcs=list(reader.pmcs))
        session[app.app_id] = stored


async def log_in_everyone(app: Any) -> Clients:
    clients = Clients(app, {})
    for reader in READERS:
        client = app.test_client()
        if reader.uid is not None:
            await sign_in_as(app, client, reader)
        clients.by_reader[reader.name] = client
    for reader in READERS:
        if reader.uid is not None:
            client = clients.by_reader[reader.name]
            clients.signed_in[reader.name] = await _session(app, client)
    return clients


async def who_changed(clients: Clients) -> list[str]:
    """Each reader whose session is no longer what sign-in gave it."""
    changed = []
    for reader in READERS:
        if reader.uid is None:
            continue
        client = clients.by_reader[reader.name]
        now = await _session(clients.app, client)
        if now != clients.signed_in[reader.name]:
            changed.append(f"{reader.name}: signed in as {clients.signed_in[reader.name]}, now {now}")
    return changed


async def sign_in_again(clients: Clients) -> None:
    """Every reader signed in as before, after something signed one of them out."""
    for reader in READERS:
        if reader.uid is not None:
            await sign_in_as(clients.app, clients.by_reader[reader.name], reader)


async def assert_everyone_is_who_they_signed_in_as(clients: Clients) -> None:
    """Every reader's roles and session as sign-in left them.

    A request that signs a reader out, or changes who holds a role, would have every answer after it
    recorded for somebody other than the reader it is filed under. Asked at the end of every part, so
    that one does not pass as a difference in behaviour, or as none."""
    changed = await who_changed(clients)
    assert not changed, "a reader is no longer who they signed in as:\n" + "\n".join(changed)


def pin_the_clock() -> Any:
    """Every reading of the wall clock, `datetime.now()` and `time.time()` alike, answers `NOW` and does
    not move. Monotonic time is left alone, so a timeout still runs out."""
    return time_machine.travel(NOW, tick=False)


def pin_the_service_key() -> None:
    """The directory's signing key, from `SERVICE_KEY_SEED`, in the file the ring would have made at `NOW`: the
    newest key and not yet old, so the ring signs with it and publishes it rather than make one of its own."""
    from asfauthz.quart import service_callers
    from asfauthz.service_identity import DIRECTORY, keys
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    directory = service_callers.ring(DIRECTORY)._directory
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    pem = Ed25519PrivateKey.from_private_bytes(SERVICE_KEY_SEED).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    path = directory / f"{NOW.strftime(keys._STAMP)}.pem"
    path.write_bytes(pem)
    path.chmod(0o600)


def pin_the_build(monkeypatch: Any) -> None:
    """The version and commit the footer states (`app.version`), which a page reads from the module as it renders.
    Nothing to pin in an app that states none."""
    if importlib.util.find_spec("app.version") is None:
        return
    version = importlib.import_module("app.version")
    monkeypatch.setattr(version, "VERSION", VERSION)
    monkeypatch.setattr(version, "COMMIT", COMMIT)


def pin_the_assets(monkeypatch: Any) -> None:
    """The fixture's asset manifest and files, whether or not a real build sits in the checkout: a build
    names its bundles by content hash, and which build a page links to is not the app's behaviour.

    The manifest is pinned in whichever module holds its path, not by that module's own path, so that
    moving the page shell's helpers moves nothing here."""
    import app.client as client

    monkeypatch.setattr(_the_module_holding("_MANIFEST_PATH"), "_MANIFEST_PATH", str(STATIC_ASSETS / "manifest.json"))
    monkeypatch.setattr(client.CLIENT, "static_folder", str(STATIC_ASSETS))


class _Stopped:
    """A `time` module whose monotonic clock does not move."""

    @staticmethod
    def monotonic() -> float:
        return 1000.0


class _Instead:
    """A module, with some of its functions answered otherwise."""

    def __init__(self, module: Any, **instead: Any) -> None:
        self._module, self._instead = module, instead

    def __getattr__(self, name: str) -> Any:
        return self._instead[name] if name in self._instead else getattr(self._module, name)


def _the_module_holding(name: str) -> Any:
    """The one module of app/ that holds `name`, wherever it has moved to - found by what it holds rather
    than imported by its path, so that moving it into a package moves nothing here. Loud where none or
    several do: a pin that finds nothing to pin pins nothing."""
    holders = [
        module
        for key, module in sorted(sys.modules.items())
        if key.startswith("app.") and module is not None and name in vars(module)
    ]
    if len(holders) != 1:
        raise RuntimeError(
            f"{len(holders)} modules of app/ hold {name} ({[m.__name__ for m in holders]}); the pin wants one"
        )
    return holders[0]


def pin_the_server_status(monkeypatch: Any) -> None:
    """The server status page's start, its uptime and the interpreter it names. The start is read when the
    module is imported, which in a worker is whenever the first test built an app; the uptime is read from
    the monotonic clock, which the wall-clock pin leaves running; and the interpreter is the machine's.
    Pinned once the app has imported its routes."""
    import platform

    status = _the_module_holding("_STARTED_AT")
    monkeypatch.setattr(status, "_STARTED_AT", NOW)
    monkeypatch.setattr(status, "_STARTED", _Stopped.monotonic())
    monkeypatch.setattr(status, "time", _Stopped)
    monkeypatch.setattr(status, "platform", _Instead(platform, python_version=lambda: PYTHON_VERSION))


SEED = 0


def seed_the_shuffle() -> None:
    """Python's own `random`, seeded at the start of every part and of every write scenario's step, so that
    each draws the same whatever ran before it in the same process."""
    import random

    random.seed(SEED)
