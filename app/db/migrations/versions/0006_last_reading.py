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

"""the last reading of each group the directory watches, and of each account

Revision ID: 0006
Revises: 0005

`seengroup` and `seenperson` hold what the next reading of LDAP is compared with (`app.directory.audit`,
`app.directory.people`), so that a restart is not where the audit log starts again: a change made while the directory
was stopped is logged at its first reading after. Both start empty, and the first reading fills them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "seengroup",
        sa.Column("dn", _TEXT(), nullable=False),
        sa.Column("members", sa.JSON(), nullable=False),
        sa.Column("owners", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("dn", name=op.f("pk_seengroup")),
    )
    op.create_table(
        "seenperson",
        sa.Column("uid", _TEXT(), nullable=False),
        sa.Column("name", _TEXT(), nullable=True),
        sa.Column("mail", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("uid", name=op.f("pk_seenperson")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("seenperson")
    op.drop_table("seengroup")
