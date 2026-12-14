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

"""The LDAP connection, against a fake directory that answers some requests, late or never."""

from __future__ import annotations

import asyncio
import datetime
import gc
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import types
from typing import TYPE_CHECKING, Any, cast

import bonsai
import pytest

from app import config
from app.directory import ldap
from app.directory.people import Person

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterator

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

_HANG_UP_AFTER_SECONDS = 5.0
"""When the fake server closes a connection, so that a client with no timeout still ends."""

_TICK_SECONDS = 0.05

_SERVER = r"""
import socket, sys, threading, time

mode, hang_up = sys.argv[1], float(sys.argv[2])
# request tag -> response tag: BindRequest, and in "search" a SearchRequest, with no entries
answers = {"silent": {}, "bind": {0x60: 0x61}, "refuse": {0x60: 0x61}, "search": {0x60: 0x61, 0x63: 0x65}}[mode]
# resultCode invalidCredentials for a refused bind, success otherwise
code = 49 if mode == "refuse" else 0
SEARCH_REQUEST, SEARCH_TAKES_SECONDS = 0x63, 0.3

def result(response, message_id):
    # the resultCode, an empty matchedDN, an empty diagnostic message
    op = bytes([response, 0x07, 0x0A, 0x01, code, 0x04, 0x00, 0x04, 0x00])
    body = bytes([0x02, len(message_id)]) + message_id + op
    return bytes([0x30, len(body)]) + body

def serve(conn):
    deadline, pending = time.monotonic() + hang_up, b""
    try:
        while (left := deadline - time.monotonic()) > 0:
            conn.settimeout(left)
            data = conn.recv(65536)
            if not data:
                break
            if not answers:
                # what arrives need not be LDAP at all - a TLS ClientHello, say
                continue
            pending += data
            while len(pending) >= 2:
                length, start = pending[1], 2
                if length & 0x80:
                    start = 2 + (length & 0x7F)
                    length = int.from_bytes(pending[2:start], "big")
                if len(pending) < start + length:
                    break
                body, pending = pending[start : start + length], pending[start + length :]
                message_id, request = body[2 : 2 + body[1]], body[2 + body[1]]
                if request == SEARCH_REQUEST:
                    time.sleep(SEARCH_TAKES_SECONDS)
                if request in answers:
                    conn.sendall(result(answers[request], message_id))
    except OSError:
        pass
    conn.close()

server = socket.create_server(("127.0.0.1", 0))
print(server.getsockname()[1], flush=True)
while True:
    conn, _ = server.accept()
    threading.Thread(target=serve, args=(conn,), daemon=True).start()
"""
"""A directory in a process of its own, so that it answers whatever this one is doing."""


def _start_directory(mode: str) -> Iterator[int]:
    server = subprocess.Popen(
        [sys.executable, "-c", _SERVER, mode, str(_HANG_UP_AFTER_SECONDS)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert server.stdout is not None
        yield int(server.stdout.readline())
    finally:
        server.kill()
        server.wait()


def _point_ldap_at(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    directory = config.LDAPConfig(uri=f"ldap://127.0.0.1:{port}", binddn="cn=test", bindpw="secret")
    configured = types.SimpleNamespace(ldap=directory, base=types.SimpleNamespace(dev_mode=False))
    monkeypatch.setattr(config, "get", lambda: configured)


@pytest.fixture
def answers_binds_only() -> Iterator[int]:
    yield from _start_directory("bind")


@pytest.fixture
def answers_nothing() -> Iterator[int]:
    yield from _start_directory("silent")


@pytest.fixture
def answers_searches() -> Iterator[int]:
    yield from _start_directory("search")


@pytest.fixture
def refuses_binds() -> Iterator[int]:
    yield from _start_directory("refuse")


def _run_child(
    imports: str, body: str, *args: str, limit: float = 30, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """`imports` then `body` in a Python process of its own, from the repository root, for what has to
    start fresh or what could take the interpreter down with it.

    `body` has `limit` seconds, from the end of `imports`: between the two, the child closes a
    descriptor this passes it, and this waits for that before the clock starts. The imports are some
    2 s of CPU - `app.directory` brings in sqlalchemy, alembic and sqlmodel - and take as long as the
    machine's load makes them. What a body does after them is milliseconds of CPU, and is what could
    hang. Timed from the start, both tests that use this timed out on a busy machine, and on one CPU
    shared with twenty busy loops, every time. An import that hung would hold the test until the run's
    own deadline: `scripts/container.sh` locally, the job's limit in CI.

    What the child writes goes to files rather than pipes: nothing reads a pipe while this waits for
    the imports, and a child that filled one before them would wait for it as this waits for the child.
    """
    ready, imported = os.pipe()
    try:
        script = f"{imports}\nimport os as _os\n_os.close({imported})\ndel _os\n{body}"
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            with subprocess.Popen(
                [sys.executable, "-c", script, *args],
                cwd=_REPO_ROOT,
                stdout=stdout,
                stderr=stderr,
                env=None if env is None else {**os.environ, **env},
                pass_fds=(imported,),
            ) as child:
                os.close(imported)
                imported = -1
                # until the child closes its copy: imported, or gone
                os.read(ready, 1)
                try:
                    child.wait(timeout=limit)
                except subprocess.TimeoutExpired:
                    child.kill()
                    raise
            stdout.seek(0)
            stderr.seek(0)
            return subprocess.CompletedProcess(
                child.args, child.returncode, stdout.read().decode(), stderr.read().decode()
            )
    finally:
        os.close(ready)
        if imported != -1:
            os.close(imported)


def test_a_child_that_writes_much_before_its_imports_end_is_answered_whole() -> None:
    """Nothing reads what the child writes while it imports: into a pipe, that much would fill it, and
    the child would wait on the pipe while this waited on the child."""
    child = _run_child("import sys\nsys.stderr.write('x' * 200_000)\nsys.stderr.flush()", "pass")

    assert (child.returncode, len(child.stderr)) == (0, 200_000)


def test_a_body_that_hangs_is_stopped_at_its_limit() -> None:
    """The child cannot skip the close that starts the clock: this puts it there, not the script."""
    with pytest.raises(subprocess.TimeoutExpired):
        _run_child("", "import time\ntime.sleep(60)", limit=1)


def test_a_child_that_dies_in_its_imports_is_answered() -> None:
    assert _run_child("raise SystemExit(7)", "pass").returncode == 7


def _open_descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


async def _measure(awaitable: Awaitable[object]) -> tuple[BaseException | None, float, int]:
    """What `awaitable` raised, the wall time it took, and how often the loop ran besides."""
    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(_TICK_SECONDS)
            ticks += 1

    beating = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    wall_before = time.monotonic()
    raised = None
    try:
        await awaitable
    except Exception as exc:
        raised = exc
    wall = time.monotonic() - wall_before
    beating.cancel()
    return raised, wall, ticks


class _Watched:
    """The descriptors the running loop is asked to watch for writing from here on, and whether it has
    been asked to watch one for reading."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.writing: list[int] = []
        self._read = asyncio.Event()
        loop = asyncio.get_running_loop()
        add_reader, add_writer = loop.add_reader, loop.add_writer

        def reader(fd: int, *args: object) -> None:
            self._read.set()
            add_reader(fd, *args)

        def writer(fd: int, *args: object) -> None:
            self.writing.append(fd)
            add_writer(fd, *args)

        monkeypatch.setattr(loop, "add_reader", reader)
        monkeypatch.setattr(loop, "add_writer", writer)

    async def run_alongside(self, operation: Awaitable[object]) -> tuple[bool, BaseException | None]:
        """Whether this coroutine ran while `operation` waited on its socket, and what `operation` raised.
        An operation that held the loop is done before anything else runs."""
        task = asyncio.ensure_future(operation)
        read = asyncio.ensure_future(self._read.wait())
        await asyncio.wait({task, read}, return_when=asyncio.FIRST_COMPLETED)
        read.cancel()
        alongside = not task.done()
        [raised] = await asyncio.gather(task, return_exceptions=True)
        return alongside, raised if isinstance(raised, BaseException) else None


async def test_a_refused_bind_says_the_credentials_were_wrong(refuses_binds, monkeypatch) -> None:
    _point_ldap_at(monkeypatch, refuses_binds)

    with pytest.raises(bonsai.AuthenticationError):
        async with ldap.connect():
            pass


async def test_a_search_the_server_never_answers_times_out(answers_binds_only, monkeypatch) -> None:
    _point_ldap_at(monkeypatch, answers_binds_only)
    monkeypatch.setattr(ldap, "TIMEOUT_SECONDS", 0.5, raising=False)

    async with ldap.connect() as conn:
        with pytest.raises((TimeoutError, bonsai.TimeoutError)):
            await ldap.Service.find_one("cn=board", conn)


async def test_waiting_for_a_search_neither_spins_nor_stops_the_loop(answers_binds_only, monkeypatch) -> None:
    """bonsai's own asyncio connection waits on a socket it also registers as writable, which is
    ready at once: it spins a core for as long as the server is silent. Asserted as that registration
    rather than as CPU time, which counts every thread of the process, and whatever else it is doing."""
    _point_ldap_at(monkeypatch, answers_binds_only)
    monkeypatch.setattr(ldap, "TIMEOUT_SECONDS", 1.0, raising=False)

    async with ldap.connect() as conn:
        watched = _Watched(monkeypatch)
        alongside, raised = await watched.run_alongside(ldap.Service.find_one("cn=board", conn))

    assert watched.writing == [], "the search waited on its socket as writable, which it is at once"
    assert alongside, "the search held the loop until it ended"
    assert isinstance(raised, (TimeoutError, bonsai.TimeoutError)), f"the search ended with {raised!r}"


async def test_waiting_for_the_bind_does_not_stop_the_loop(answers_nothing, monkeypatch) -> None:
    """Every other request waits on whatever holds the loop, so a slow directory must not."""
    _point_ldap_at(monkeypatch, answers_nothing)
    monkeypatch.setattr(ldap, "TIMEOUT_SECONDS", 1.0, raising=False)

    async def bind() -> None:
        async with ldap.connect():
            pass

    raised, wall, ticks = await _measure(bind())

    assert ticks >= 0.5 * wall / _TICK_SECONDS, f"the loop ran {ticks} times in {wall:.2f}s"
    assert isinstance(raised, (TimeoutError, bonsai.TimeoutError)), f"the bind ended with {raised!r}"


async def test_a_bind_that_never_finishes_leaves_no_socket_behind(answers_nothing, monkeypatch) -> None:
    """A slow directory, or a client gone mid-bind, must not cost a descriptor per request."""
    _point_ldap_at(monkeypatch, answers_nothing)
    monkeypatch.setattr(ldap, "TIMEOUT_SECONDS", 0.2, raising=False)

    async def bind() -> None:
        async with ldap.connect():
            pass

    # libldap keeps what it opens on its first use for the life of the process
    with pytest.raises((TimeoutError, bonsai.TimeoutError)):
        await bind()
    gc.collect()
    before = _open_descriptors()
    for _ in range(5):
        with pytest.raises((TimeoutError, bonsai.TimeoutError)):
            await bind()
    gc.collect()

    assert _open_descriptors() == before, f"{_open_descriptors() - before} descriptors outlived five timed-out binds"


async def test_a_write_the_server_never_answers_times_out(answers_binds_only, monkeypatch) -> None:
    _point_ldap_at(monkeypatch, answers_binds_only)
    monkeypatch.setattr(ldap, "TIMEOUT_SECONDS", 0.5, raising=False)

    async with ldap.connect() as conn:
        with pytest.raises((TimeoutError, bonsai.TimeoutError)):
            await ldap.Project.add("new", ["owner"], conn)

        group = ldap.Service(ldap_entry=bonsai.LDAPEntry(f"cn=board,{ldap.Service.base()}", conn._conn))
        group.add_member("someone")
        with pytest.raises((TimeoutError, bonsai.TimeoutError)):
            await group.modify(conn)


async def test_two_searches_at_once_on_one_connection_both_get_their_answer(answers_searches, monkeypatch) -> None:
    """A socket has one reader, so a second wait started alongside the first takes it over."""
    _point_ldap_at(monkeypatch, answers_searches)
    monkeypatch.setattr(ldap, "TIMEOUT_SECONDS", 3.0, raising=False)

    async with ldap.connect() as conn:
        found = await asyncio.gather(
            ldap.Service.find_many("cn=board", conn), ldap.Service.find_many("cn=tooling", conn), return_exceptions=True
        )

    assert found == [[], []], f"the two searches ended with {found!r}"


_CONNECT_IMPORTS = r"""
import asyncio, sys, types
import bonsai
from app import config
from app.directory import ldap
"""

_CONNECT_WITH_DEBUG = r"""
directory = config.LDAPConfig(uri=f"ldap://127.0.0.1:{sys.argv[1]}", binddn="cn=test", bindpw="secret")
config.get = lambda: types.SimpleNamespace(ldap=directory)
bonsai.set_debug(True)

async def main():
    async with ldap.connect():
        pass

asyncio.run(main())
"""


def test_the_handshake_is_made_synchronously(answers_binds_only) -> None:
    """bonsai's asynchronous connect has a GnuTLS bug, and production's libldap is built on GnuTLS.

    bonsai says which it used only in its debug output, which a process of its own can turn on."""
    child = _run_child(_CONNECT_IMPORTS, _CONNECT_WITH_DEBUG, str(answers_binds_only))

    assert child.returncode == 0, f"exit {child.returncode}: {child.stderr[-2000:]}"
    assert "set connecting async: 0" in child.stdout, f"bonsai said: {child.stdout[-2000:]}"


_CANCEL_IMPORTS = r"""
import asyncio, sys, types
from app import config
from app.directory import ldap
"""

_CANCEL_MID_SEARCH = r"""
directory = config.LDAPConfig(uri=f"ldap://127.0.0.1:{sys.argv[1]}", binddn="cn=test", bindpw="secret")
config.get = lambda: types.SimpleNamespace(ldap=directory)
ldap.TIMEOUT_SECONDS = 1.0

async def search():
    async with ldap.connect() as conn:
        await ldap.Service.find_one("cn=board", conn)

async def main():
    task = asyncio.create_task(search())
    await asyncio.sleep(0.5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        print("cancelled", flush=True)
    # past the timeout, which is when anything still holding the handle wakes up to it
    await asyncio.sleep(2.0)

asyncio.run(main())
"""


def test_a_request_cancelled_mid_search_leaves_the_process_standing(answers_binds_only) -> None:
    """Quart cancels a handler whose client goes away, which can be in the middle of a search.

    In a process of its own, because what this guards against is the interpreter dying."""
    child = _run_child(_CANCEL_IMPORTS, _CANCEL_MID_SEARCH, str(answers_binds_only))

    assert child.returncode == 0, f"exit {child.returncode}: {child.stderr[-2000:]}"
    assert "cancelled" in child.stdout, "the search ended before it could be cancelled"
    assert child.stderr == "", f"the cancelled search left a trace behind it: {child.stderr[-2000:]}"


def _account(**attributes: str) -> ldap.People:
    entry = bonsai.LDAPEntry("uid=jane,ou=people,dc=apache,dc=org")
    for name, value in attributes.items():
        entry[name] = [value]
    return ldap.People(ldap_entry=entry)


def test_an_account_is_read_as_the_directorys_person_with_its_apache_address_first() -> None:
    """What BAT's roster is loaded with: the uid, `cn` as the public name, and the apache.org address
    before `mail`."""
    jane = _account(uid="jane", cn="Jane Doe", mail="jane@example.org")

    assert jane.person() == Person(uid="jane", name="Jane Doe", mail=("jane@apache.org", "jane@example.org"))


def test_a_mail_that_is_the_apache_address_is_not_listed_twice() -> None:
    jane = _account(uid="jane", cn="Jane Doe", mail="jane@apache.org")

    assert jane.person() == Person(uid="jane", name="Jane Doe", mail=("jane@apache.org",))


def test_an_account_without_mail_or_cn_keeps_its_apache_address() -> None:
    assert _account(uid="jane").person() == Person(uid="jane", name=None, mail=("jane@apache.org",))


def test_an_entry_without_a_uid_is_no_account() -> None:
    assert _account(cn="Jane Doe", mail="jane@example.org").person() is None


@pytest.fixture
def west_of_utc() -> Iterator[None]:
    """The machine's zone ten hours behind UTC, where a time read in the local zone falls on the day before."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", "WST+10")
        time.tzset()
        yield
    time.tzset()


def test_the_day_an_account_was_created_is_the_day_in_utc_whatever_the_machines_zone(west_of_utc) -> None:
    """An account LDAP made at 02:00 UTC on 1 September was made on 1 September, wherever BAT runs."""
    assert ldap.day_of("20260901020000Z", "jane") == datetime.date(2026, 9, 1)
    assert ldap.day_of("20260901010000+0200", "jane") == datetime.date(2026, 8, 31)


def test_an_account_says_when_it_was_created_as_ldap_writes_it() -> None:
    assert _account(uid="jane", createTimestamp="20260901020000Z").created() == "20260901020000Z"
    assert _account(uid="jane").created() is None


def test_a_stamp_that_is_not_generalized_time_has_no_day() -> None:
    assert ldap.day_of("last tuesday", "jane") is None


@pytest.mark.parametrize(
    ("written", "day"),
    [
        ("20260901020000Z", datetime.date(2026, 9, 1)),
        ("20260901020000z", datetime.date(2026, 9, 1)),
        ("20260901020000.123Z", datetime.date(2026, 9, 1)),
        ("20260901020000,5Z", datetime.date(2026, 9, 1)),
        ("20260901010000+0200", datetime.date(2026, 8, 31)),
        ("20260901010000+02", datetime.date(2026, 8, 31)),
        ("20260831200000-0600", datetime.date(2026, 9, 1)),
        ("20260831200000.5-06", datetime.date(2026, 9, 1)),
    ],
)
def test_each_form_of_generalized_time_a_server_may_write_is_read(
    west_of_utc, written: str, day: datetime.date
) -> None:
    """RFC 4517 3.3.13: a fraction of the second after `.` or `,`, and `Z` or an offset in hours, with or
    without minutes."""
    assert ldap.day_of(written, "jane") == day


@pytest.mark.parametrize(
    "written",
    [
        "2026090102Z",  # no minutes or seconds: generalized time allows it, a server does not write it
        "202609010200Z",  # no seconds
        "20260901020000",  # no zone: local to a server nobody knows
        "20261301020000Z",  # no 13th month
        "20260901020000+2",
        "20260901020000 Z",
    ],
)
def test_a_time_without_minutes_seconds_or_zone_is_no_day_rather_than_a_guess(written: str) -> None:
    assert ldap.day_of(written, "jane") is None


class _Written:
    """bonsai's connection, recording each write it is asked to send."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def add(self, entry: Any, timeout: float) -> None:
        self.sent.append(f"add {entry.dn}")


@pytest.mark.parametrize("operation", ["add", "modify"])
@pytest.mark.parametrize("dev_mode", [True, False])
async def test_dev_mode_sends_no_write_to_ldap_and_otherwise_each_is_sent(monkeypatch, operation, dev_mode) -> None:
    """The only LDAP a dev instance has is the Foundation's: every write the directory makes goes through
    `Connection`, which refuses it there - an undo of the audit page as much as a change of the roster's."""
    configured = types.SimpleNamespace(base=types.SimpleNamespace(dev_mode=dev_mode))
    monkeypatch.setattr(config, "get", lambda: configured)
    written = _Written()
    entry = bonsai.LDAPEntry("cn=arbustum,ou=project,ou=groups,dc=apache,dc=org")
    modified: list[str] = []

    async def modify(timeout: float) -> None:
        modified.append(str(entry.dn))

    monkeypatch.setattr(entry, "modify", modify, raising=False)
    connection = ldap.Connection(cast("Any", written))

    if dev_mode:
        with pytest.raises(ldap.NotWrittenError, match="dev mode writes no LDAP"):
            await getattr(connection, operation)(entry)
    else:
        await getattr(connection, operation)(entry)

    sent = [f"add {entry.dn}"] if operation == "add" else [str(entry.dn)]
    assert written.sent + modified == ([] if dev_mode else sent)


def _dev_mode(monkeypatch: pytest.MonkeyPatch, dev_mode: bool) -> None:
    configured = types.SimpleNamespace(base=types.SimpleNamespace(dev_mode=dev_mode))
    monkeypatch.setattr(config, "get", lambda: configured)


def _unopened() -> Any:
    """bonsai's connection as `ldap.connect` makes it, never opened: it sends nothing anywhere."""
    return ldap._ReadableConnection(bonsai.LDAPClient("ldap://127.0.0.1:1"))


def _answering(monkeypatch: pytest.MonkeyPatch) -> list[bonsai.LDAPEntry]:
    """bonsai's own search, answering one group bound to the connection asked, as bonsai binds what a search answers:
    two members, and an attribute named as LDAP may name it."""
    answered: list[bonsai.LDAPEntry] = []

    async def search(self: Any, *_args: Any, **_kwargs: Any) -> list[bonsai.LDAPEntry]:
        entry = bonsai.LDAPEntry("cn=arbustum,ou=project,ou=groups,dc=apache,dc=org", self)
        entry["member"] = ["uid=bt,ou=people,dc=apache,dc=org", "uid=rwest,ou=people,dc=apache,dc=org"]
        entry["Owner"] = ["uid=bt,ou=people,dc=apache,dc=org"]
        answered.append(entry)
        return [entry]

    monkeypatch.setattr(bonsai.asyncio.AIOLDAPConnection, "search", search, raising=False)
    return answered


def _held(entry: bonsai.LDAPEntry) -> dict[str, list[str]]:
    return {name: [str(value) for value in values] for name, values in entry.items() if name != "dn"}


@pytest.mark.parametrize("write", ["modify", "rename", "delete"])
async def test_in_dev_mode_an_entry_a_search_answers_can_send_no_write_of_its_own(monkeypatch, write) -> None:
    """`LDAPEntry.modify` and `.rename` send from the entry, round every guard on the connection: an entry bound to no
    connection has nothing to send them with (#25). Whoever searches: `Connection`, or the connection itself."""
    _dev_mode(monkeypatch, True)
    answered = _answering(monkeypatch)
    conn = _unopened()

    [through_connection] = await ldap.Connection(conn).search("ou=project,ou=groups,dc=apache,dc=org", None, [])
    [through_bonsai] = await conn.search("ou=project,ou=groups,dc=apache,dc=org")

    for entry in (through_connection, through_bonsai):
        assert (str(entry.dn), _held(entry)) == (str(answered[0].dn), _held(answered[0]))
        assert entry["owner"] == entry["Owner"], "found whatever the case it is asked in, as bonsai's own"
        calls = {
            "modify": entry.modify,
            "rename": lambda e=entry: e.rename("cn=x,dc=apache,dc=org"),
            "delete": entry.delete,
        }
        with pytest.raises(ValueError, match="LDAPConnection is not set"):
            calls[write]()


async def test_outside_dev_mode_an_entry_a_search_answers_is_the_one_bonsai_answered(monkeypatch) -> None:
    """The directory's own writes are made of the entries it read, and need their connection."""
    _dev_mode(monkeypatch, False)
    answered = _answering(monkeypatch)

    [entry] = await ldap.Connection(_unopened()).search("ou=project,ou=groups,dc=apache,dc=org", None, [])

    assert entry is answered[0]


@pytest.mark.parametrize(
    "write",
    [
        lambda conn: conn.add(bonsai.LDAPEntry("cn=x,dc=apache,dc=org")),
        lambda conn: conn.delete("cn=x,dc=apache,dc=org"),
        lambda conn: conn.modify_password("uid=bt,ou=people,dc=apache,dc=org", "new"),
        lambda conn: conn.paged_search("dc=apache,dc=org", 2, page_size=10),
        lambda conn: conn.virtual_list_search("dc=apache,dc=org", 2, sort_order=["cn"]),
    ],
    ids=["add", "delete", "modify_password", "paged_search", "virtual_list_search"],
)
@pytest.mark.parametrize("dev_mode", [True, False])
async def test_in_dev_mode_bonsai_s_own_connection_sends_no_write(monkeypatch, write, dev_mode) -> None:
    """A caller holding the connection itself, and `LDAPEntry.delete`, which asks it, write past `Connection`; and a
    paged or virtual list search answers entries bound to it (#25). Outside dev mode each reaches bonsai, which finds
    the connection closed."""
    _dev_mode(monkeypatch, dev_mode)

    with pytest.raises((ldap.NotWrittenError, bonsai.ClosedConnection)) as raised:
        result = write(_unopened())
        if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
            await result

    assert type(raised.value) is (ldap.NotWrittenError if dev_mode else bonsai.ClosedConnection), raised.value
