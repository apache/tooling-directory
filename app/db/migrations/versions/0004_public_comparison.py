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

"""the comparison of the public files with Whimsy's

Revision ID: 0004
Revises: 0003

`publiccomparison` holds, per public file, the last comparison with Whimsy's copy: where the two differ, since when,
and since when they agree (`app.directory.comparison`).
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

import app.db.engine

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TEXT = sqlmodel.sql.sqltypes.AutoString
_TIME = app.db.engine.UTCDateTime


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "publiccomparison",
        sa.Column("name", _TEXT(), nullable=False),
        sa.Column("checked_at", _TIME(timezone=True), nullable=True),
        sa.Column("compared_at", _TIME(timezone=True), nullable=True),
        sa.Column("failed", _TEXT(), nullable=True),
        sa.Column("seen", sa.JSON(), nullable=False),
        sa.Column("agrees_since", _TIME(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_publiccomparison")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("publiccomparison")
