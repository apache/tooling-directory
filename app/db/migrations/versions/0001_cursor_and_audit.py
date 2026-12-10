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

"""the directory's place in the roster's changes, and its audit log of LDAP

Revision ID: 0001
Revises:

The tables BAT core's database held for the directory until now, in the shapes they had there at its
revision 0039: `rostercursor`, where the directory has got in the roster's changes, and `directoryaudit`,
one row per change to a group or an account in LDAP it made or saw. They start empty; the next revision
fills them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

import app.db.engine

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TEXT = sqlmodel.sql.sqltypes.AutoString
_TIME = app.db.engine.UTCDateTime


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "rostercursor",
        sa.Column("consumer", _TEXT(), nullable=False),
        sa.Column("applied_through", sa.Integer(), nullable=False),
        sa.Column("stopped_at", sa.Integer(), nullable=True),
        sa.Column("detail", _TEXT(), nullable=True),
        sa.Column("at", _TIME(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("consumer", name=op.f("pk_rostercursor")),
    )
    op.create_table(
        "directoryaudit",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("entry", _TEXT(), nullable=False),
        sa.Column("attribute", _TEXT(), nullable=False),
        sa.Column("change", _TEXT(), nullable=False),
        sa.Column("value", _TEXT(), nullable=True),
        sa.Column("before", _TEXT(), nullable=True),
        sa.Column("by", _TEXT(), nullable=True),
        sa.Column("roster_change", sa.Integer(), nullable=True),
        sa.Column("unexpected", sa.Boolean(), nullable=False),
        sa.Column("settled_how", _TEXT(), nullable=True),
        sa.Column("settled_by", _TEXT(), nullable=True),
        sa.Column("settled_at", _TIME(timezone=True), nullable=True),
        sa.Column("at", _TIME(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_directoryaudit")),
    )
    op.create_index(op.f("ix_directoryaudit_entry"), "directoryaudit", ["entry"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_directoryaudit_entry"), table_name="directoryaudit")
    op.drop_table("directoryaudit")
    op.drop_table("rostercursor")
