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

"""What an admin can look at: how the server is doing, and what the database holds."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import logging
import platform
import time
from typing import TYPE_CHECKING, Final

import pydantic
import quart
import quart_schema
import sqlalchemy

from app import access, config, db, directory, pubsub, read_only
from app.db.models import DBBase
from app.directory import audit, comparison, drift, people, public, roles
from app.directory import service as directory_service
from app.when import when

from . import ADMIN
from . import server_log as logs

if TYPE_CHECKING:
    import werkzeug.wrappers

_LOGGER: Final = logging.getLogger(__name__)

_STARTED: Final = time.monotonic()
_STARTED_AT: Final = datetime.datetime.now(datetime.UTC)


class DataFilter(pydantic.BaseModel):
    page_size: int = pydantic.Field(default=100, ge=1, le=1000)
    offset: int = pydantic.Field(default=0, ge=0)


async def _database_revision() -> str | None:
    """The migration the database is at, as alembic recorded it."""
    async with db.session() as session:
        result = await session.execute(sqlalchemy.text("SELECT version_num FROM alembic_version"))
        return result.scalar_one_or_none()


@ADMIN.route("/server-status")
async def server_status() -> str:
    app_config = config.get()
    uptime = datetime.timedelta(seconds=int(time.monotonic() - _STARTED))
    return await quart.render_template(
        "server_status.html",
        rows=[
            ("Started", f"{_STARTED_AT:%Y-%m-%d %H:%M:%S %Z} ({uptime} ago)"),
            ("Python", platform.python_version()),
            ("Dev mode", "on" if app_config.base.dev_mode else "off"),
            ("Database", str(db.db_path())),
            ("Database revision", await _database_revision() or "none"),
            ("Outgoing mail", app_config.smtp.host if app_config.smtp is not None else "none - no smtp block"),
            ("LDAP", "configured" if app_config.is_ldap_configured() else "none - no ldap block"),
            ("Roster", app_config.roster.url),
            ("Read-only", _read_only_row(await read_only.state())),
        ],
        cursor=await directory_service.get_roster_cursor(directory.CONSUMER),
        idle=directory.idle(),
        ldap_configured=app_config.is_ldap_configured(),
        reading=people.last_reading(),
        admins=roles.admins_read(),
        secretaries=roles.secretaries_read(),
        pubsub_configured=app_config.is_pubsub_configured(),
        listeners={name: _listener(health) for name, health in pubsub.health().items()},
        recent_events=_recent_events(),
        comparison=drift.last_drift(),
        comparison_failed=drift.last_failure(),
        report=drift.last_report(),
        report_failed=drift.last_report_failure(),
    )


_LISTENER_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("state", "State"),
    ("last_payload", "Last heard"),
    ("reconnects_last_24h", "Reconnects in 24 h"),
    ("last_reconnect", "Last reconnect"),
    ("catch_ups_last_24h", "Catch-ups in 24 h"),
)
"""What the page shows of a listener's health, and the words it heads each with. Not its last errors, whose text
is an exception's and can name a uid or an address: the page says there is one, and the log says what."""


def _recent_events() -> list[tuple[str, pubsub.Heard]]:
    """What the listeners heard and did lately, each with the listener's name, the newest first: the topic and the
    outcome of each, and nothing of the payload."""
    heard = [(name, event) for name, health in pubsub.health().items() for event in health.recent()]
    return sorted(heard, key=lambda named: named[1].at, reverse=True)


def _listener(health: pubsub.ListenerHealth) -> dict[str, object]:
    dumped = health.model_dump()
    shown: dict[str, object] = {
        label: "never"
        if (value := dumped[field]) is None
        else f"{value:%Y-%m-%d %H:%M:%S %Z}"
        if isinstance(value, datetime.datetime)
        else value
        for field, label in _LISTENER_COLUMNS
    }
    failed = [what for what in ("last_error", "last_catch_up_error") if dumped[what] is not None]
    shown["Errors"] = "in the log" if failed else "none"
    return shown


BROWSABLE: Final[dict[str, tuple[str, ...]]] = {
    # not `detail`, which says why a change of the roster's failed, and can name the uid it was for
    "rostercursor": ("consumer", "applied_through", "stopped_at", "at"),
    "accountcreated": ("uid", "stamp", "source", "note"),
    # not `seen`, a list of paths that the comparison page shows
    "publiccomparison": ("name", "checked_at", "failed", "agrees_since"),
    "systembanner": ("id", "message", "read_only", "set_by", "set_at"),
}
"""Each table an admin may browse, with the columns shown. Name no column holding personal data: a
name, an address, anything from a document."""

NOT_BROWSABLE: Final[frozenset[str]] = frozenset({"directoryaudit", "seengroup", "seenperson"})
"""The tables deliberately kept out of the browser, because what they hold is the Secretary's: the audit log, and the
last reading of LDAP it is found against."""


SHOWN: Final = 200
"""The most differences of one file the comparison page lists: on a deployment whose names are test data, every account
differs."""


@ADMIN.route("/public-comparison")
async def public_comparison() -> str:
    """Each public file against Whimsy's copy (`app.directory.comparison`): where they differ, never what either
    holds."""
    now = datetime.datetime.now(datetime.UTC)
    held = await directory_service.get_public_comparisons()
    files = []
    for name in public.FILES:
        row = held.get(name)
        lasting = comparison.lasting(row, now) if row else []
        files.append(
            {
                "name": name,
                "row": row,
                "lasting": lasting[:SHOWN],
                "lasting_count": len(lasting),
                "recent_count": len(row.seen) - len(lasting) if row else 0,
            }
        )
    return await quart.render_template(
        "public_comparison.html",
        files=files,
        whimsy=config.get().whimsy,
        lasting_for=int(comparison.LASTING.total_seconds() // 60),
        shown=SHOWN,
        when=when,
    )


@ADMIN.route("/data")
@ADMIN.route("/data/<table_name>")
@quart_schema.validate_querystring(DataFilter)
async def data(query_args: DataFilter, table_name: str | None = None) -> str:
    """Browse the rows of the tables `BROWSABLE` lists, and only the columns it names for each.

    Opt-in rather than read from the metadata: Admin is the Tooling PMC and infra root, who do not
    read the directory, and a table read from the metadata would show a person's name and
    address the moment its model existed. tests/test_admin_data.py fails on a
    table that is in neither `BROWSABLE` nor `NOT_BROWSABLE`, so each new model is a decision."""
    tables = {table.name: table for table in DBBase.metadata.sorted_tables if table.name in BROWSABLE}
    if table_name is None:
        table_name = next(iter(tables), None)
    elif table_name not in tables:
        quart.abort(404, description=f"There is no table '{table_name}'")

    columns: list[str] = []
    records: list[dict[str, object]] = []
    if table_name is not None:
        table = tables[table_name]
        columns = list(BROWSABLE[table_name])
        statement = (
            sqlalchemy.select(*(table.c[name] for name in columns))
            .limit(query_args.page_size)
            .offset(query_args.offset)
        )
        async with db.session() as session:
            records = [dict(row._mapping) for row in await session.execute(statement)]

    return await quart.render_template(
        "data-browser.html",
        tables=list(tables),
        table_name=table_name,
        columns=columns,
        records=records,
    )


class LogFilter(pydantic.BaseModel):
    """What `/admin/server-log` shows: the entries of `level` or above whose message holds `q`, in pages of `size`,
    the newest first. Each is bounded, so no address asks for more than a page of 500."""

    level: logs.Level = "all"
    q: str = pydantic.Field("", max_length=200)
    page: int = pydantic.Field(1, ge=1, le=100_000)
    size: int = 100
    seen: int | None = pydantic.Field(None, ge=0, le=100_000_000)
    """How many entries matched when the reader began paging, which the Newer and Older links carry."""

    @pydantic.field_validator("size")
    @classmethod
    def _a_size_offered(cls, size: int) -> int:
        if size not in (50, 100, 500):
            raise ValueError("a page holds 50, 100 or 500 entries")
        return size


@ADMIN.route("/server-log")
@quart_schema.validate_querystring(LogFilter)
async def server_log(query_args: LogFilter) -> str:
    """The log and its rotated backups, filtered, then cut into pages (`app.admin.server_log`)."""
    logging_file = config.get().logging.file_path
    if logging_file is None:
        quart.abort(404)
    asked = logs.Query(query_args.level, query_args.q, query_args.page, query_args.size, query_args.seen)
    shown = await asyncio.to_thread(logs.page, logging_file, asked)
    return await quart.render_template("server_log.html", shown=shown, query=query_args)


def _read_only_row(state: read_only.State) -> str:
    """Whether the directory is read-only, and by which switch: the reason is on the banner of every page."""
    if not state.read_only:
        return "no"
    by = " and ".join(name for name, on in (("the banner", state.by_banner), ("the file", state.by_file)) if on)
    return f"yes, by {by}"


@dataclasses.dataclass
class BannerQuery:
    reuse: int | None = None
    """A banner set before, whose message the form starts from."""


_MAX_BANNER: Final = 1000
"""The longest message the banner takes: it is on every page, and in every refusal."""


@ADMIN.route("/banner")
@quart_schema.validate_querystring(BannerQuery)
async def banner(query_args: BannerQuery) -> str:
    """The banner on every page, and the switch that makes the directory read-only (`app.read_only`): what is in
    force, the form that changes it, and the messages set before, to use again."""
    current = await directory_service.get_system_banner()
    draft = current
    # sqlite keys are signed 64-bit, and a larger one is an error before it is a miss
    if query_args.reuse is not None and 0 < query_args.reuse < 2**63:
        draft = await directory_service.get_system_banner_by_id(query_args.reuse) or current
    return await quart.render_template(
        "banner.html",
        current=current,
        draft_message=draft.message if draft else "",
        draft_read_only=draft.read_only if draft else False,
        history=await directory_service.get_system_banner_history(),
        state=await read_only.state(),
        flag_file=read_only.flag_file(),
        max_message=_MAX_BANNER,
    )


@ADMIN.route("/banner", methods=["POST"])
@read_only.let_through
async def set_banner() -> werkzeug.wrappers.Response | tuple[str, int]:
    """Put a banner in force, or clear it. Allowed while the directory is read-only: it is how the directory is made
    writable. Made writable, it catches up on the roster's changes at once, rather than at the next hour."""
    if (await read_only.state()).by_file:
        # the file is for while the database is copied: a row written now could land in the copy that is left behind
        return f"{read_only.flag_file()} exists: remove it on the server before changing the banner.", 409
    form = await quart.request.form
    clear = form.get("action") == "clear"
    message = "" if clear else " ".join(form.get("message", "").split())
    if len(message) > _MAX_BANNER:
        return f"The message is {len(message)} characters long, and the banner takes {_MAX_BANNER} at most.", 422
    making_read_only = not clear and form.get("readonly") == "on"
    reader = await access.current_user()
    await directory_service.set_system_banner(message, making_read_only, reader.uid if reader else "")
    _LOGGER.warning("read-only: banner set by an admin; read-only %s", making_read_only)
    if not (await read_only.state()).read_only:
        quart.current_app.add_background_task(audit.flush)
        quart.current_app.add_background_task(directory.catch_up)
    return quart.redirect(quart.url_for(".banner"))
