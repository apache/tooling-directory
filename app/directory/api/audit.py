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

"""The directory's audit log of LDAP, and settling a change somebody made round the roster. See
docs/directory-service.md.

The Secretary's and an admin's, as the server status page is.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

import quart
from asfauthz.quart.access import reader_or_abort, require_role
from asfauthz.quart.api import API
from asfauthz.roles import Role

from app.directory import service, settle

if TYPE_CHECKING:
    from app.directory.tables import DirectoryAudit

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

_AUDIT_ROWS: Final[int] = 200
"""The newest changes a page shows; the rest are in the admin data browser."""


@API.route("/directory/audit", methods=["GET"])
@require_role(Role.SECRETARY, Role.ADMIN, to="read the directory's audit log")
async def directory_audit() -> tuple[list[dict[str, Any]], int]:
    """The newest changes to LDAP the directory made or saw, newest first: what changed on which entry,
    who LDAP names as having made it, and, for the directory's own writes, the roster change it carried
    out. `?unexpected=true` keeps only the changes somebody else made to a group the directory writes.
    `?limit=` up to 200."""
    try:
        limit = min(max(int(quart.request.args.get("limit", _AUDIT_ROWS)), 1), _AUDIT_ROWS)
    except ValueError:
        return [], 400
    rows = await service.get_directory_audit(limit, unexpected=quart.request.args.get("unexpected") == "true")
    return [
        {
            "id": row.id,
            "at": row.at.isoformat(),
            "entry": row.entry,
            "attribute": row.attribute,
            "change": row.change,
            "value": row.value,
            "before": row.before,
            "by": row.by,
            "roster_change": row.roster_change,
            "unexpected": row.unexpected,
            "settled_how": row.settled_how,
            "settled_by": row.settled_by,
        }
        for row in rows
    ], 200


def _row(row: DirectoryAudit) -> dict[str, Any]:
    return {"id": row.id, "settled_how": row.settled_how, "settled_by": row.settled_by}


async def _settle(settling: Any, row_id: int) -> tuple[dict[str, Any], int]:
    reader = await reader_or_abort()
    try:
        return _row(await settling(row_id, reader.uid)), 200
    except settle.NotFoundError as ex:
        quart.abort(404, description=str(ex))
    except settle.NotSettleableError as ex:
        quart.abort(409, description=str(ex))
    except settle.LdapWriteError as ex:
        _LOGGER.exception("directory: LDAP could not be written to settle audit row %s", row_id)
        quart.abort(503, description=f"LDAP could not be written, so nothing was settled: {ex}")
    except settle.RosterUnavailableError:
        _LOGGER.exception("directory: the roster could not be asked to settle audit row %s", row_id)
        quart.abort(503, description="the roster cannot be asked now: try again")
    except settle.NotRecordedError as ex:
        _LOGGER.exception("directory: audit row %s was put back and not marked", row_id)
        quart.abort(500, description=str(ex))
    except Exception:
        _LOGGER.exception("directory: could not settle audit row %s", row_id)
        # past the point where LDAP is written, `undo` raises `NotRecordedError`: this is before it
        quart.abort(500, description="nothing was settled, and LDAP was not touched")


@API.route("/directory/audit/<int:row_id>/undo", methods=["POST"])
@require_role(Role.SECRETARY, Role.ADMIN, to="put LDAP back")
async def directory_undo(row_id: int) -> tuple[dict[str, Any], int]:
    """Put a group back as it was before a change somebody made round the roster, and mark it undone."""
    return await _settle(settle.undo, row_id)


@API.route("/directory/audit/<int:row_id>/keep", methods=["POST"])
@require_role(Role.SECRETARY, Role.ADMIN, to="settle a change made round the roster")
async def directory_keep(row_id: int) -> tuple[dict[str, Any], int]:
    """Let a change somebody made round the roster stand, and mark it kept."""
    return await _settle(settle.keep, row_id)
