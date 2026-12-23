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

"""The alias table the directory reads names by (`app.aliases`), which the roster owns and answers
(`GET /api/roster/aliases`, apache/tooling-migration#82). The directory keeps the last table it read in its state
directory, as `aliases.json`: it starts with that one (`load_kept`), reads the roster's before it serves (`read`),
and again every hour (`read_again`). Where the roster does not answer, the table kept last stays in use. A
directory that has never read one does not start, rather than give ids from nothing."""

from __future__ import annotations

import json
import logging
import os
from typing import TYPE_CHECKING, Any, Final

import pydantic

from app import aliases, config
from app.roster import client as roster_client

if TYPE_CHECKING:
    import pathlib

_LOGGER: Final = logging.getLogger(__name__)

KEPT: Final = "aliases.json"
"""The file in the state directory that holds the last table the roster answered."""


_NOT_ANSWERED: Final = (roster_client.UnavailableError, roster_client.RefusedError, ValueError)
"""What asking the roster raises where it does not answer the table: a 400 is `ValueError` (`service_http.outcome`)."""


class NotKeptError(RuntimeError):
    """The roster did not answer the alias table, and none was kept: the directory does not start."""


def _kept() -> pathlib.Path:
    return config.get().base.state_dir_path / KEPT


def load_kept() -> bool:
    """Use the table kept last, where there is one that reads as a table; whether there was. Logged where the file
    is there and does not read: it is then as good as none."""
    path = _kept()
    try:
        aliases.use(json.loads(path.read_text("utf-8")))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, pydantic.ValidationError) as error:
        _LOGGER.error("directory: the alias table kept in %s does not read: %s", path, error)
        return False
    return True


def _keep(table: dict[str, Any]) -> None:
    """`table` in the state directory, whole or not at all: written beside it and moved over it. Logged where it
    cannot be: the table is in use all the same, and the one kept before stays for the next start."""
    path = _kept()
    written = path.with_name(f".{KEPT}.new")
    try:
        written.write_text(json.dumps(table), "utf-8")
        os.replace(written, path)
    except OSError as error:
        _LOGGER.error("directory: the alias table read is in use, and not kept in %s: %s", path, error)
        written.unlink(missing_ok=True)


async def read() -> None:
    """Before the directory serves: the roster's table, used and kept; where the roster does not answer, the one kept
    last (`load_kept`); and `NotKeptError` where there is neither."""
    try:
        await _read()
    except _NOT_ANSWERED as error:
        if not load_kept():
            raise NotKeptError(f"the roster did not answer the alias table, and none is kept: {error}") from error
        _LOGGER.warning("directory: the roster did not answer the alias table, the one kept last is in use: %s", error)


async def read_again() -> None:
    """Every hour: the roster's table, which changes when the roster is deployed with another. Where the roster does
    not answer, the table in use stays, and that is logged."""
    try:
        await _read()
    except _NOT_ANSWERED as error:
        _LOGGER.warning("directory: the alias table was not read again: %s: %s", type(error).__name__, error)


async def _read() -> None:
    table = await roster_client.aliases()
    if not any(table.values()):
        # the table's shape, and no entry in it: used, it would give every body the slug of its name, and kept, it
        # would go on doing so across a restart
        raise roster_client.UnavailableError("the roster answered an alias table with no entry in it")
    aliases.use(table)
    _keep(table)
