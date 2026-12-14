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

"""when the accounts LDAP dates wrongly were made

Revision ID: 0003
Revises: 0002

`accountcreated` holds the creation dates the directory answers before LDAP's (apache/tooling-migration#40), and
starts with the 1995 corrections Whimsy made in `override-dates.rb`, from `data/0003_override_dates.txt`: the
file is read here, once, and never again.
"""

import pathlib
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TEXT = sqlmodel.sql.sqltypes.AutoString

_CORRECTIONS = pathlib.Path(__file__).parent.parent / "data" / "0003_override_dates.txt"


def _corrections() -> list[dict[str, str | None]]:
    """Each line of the file that is not a comment: a uid, its stamp, and a note where the line has one."""
    rows: list[dict[str, str | None]] = []
    for line in _CORRECTIONS.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        uid, stamp, *note = line.split(maxsplit=2)
        rows.append({"uid": uid, "stamp": stamp, "source": "whimsy:override-dates", "note": note[0] if note else None})
    return rows


def upgrade() -> None:
    """Upgrade schema."""
    table = op.create_table(
        "accountcreated",
        sa.Column("uid", _TEXT(), nullable=False),
        sa.Column("stamp", _TEXT(), nullable=False),
        sa.Column("source", _TEXT(), nullable=False),
        sa.Column("note", _TEXT(), nullable=True),
        sa.PrimaryKeyConstraint("uid", name=op.f("pk_accountcreated")),
    )
    op.bulk_insert(table, _corrections())


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("accountcreated")
