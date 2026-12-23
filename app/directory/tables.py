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

"""The directory's tables (`app.db`): its place in the roster's changes and its audit log of LDAP. Read and written
through `app.directory.service`."""

# NOTE: this module deliberately omits the __future__ annotations import: sqlmodel resolves
# the model fields at class creation and does not support postponed (string) annotations.

import datetime

import sqlalchemy
import sqlmodel

from app.db.engine import UTCDateTime
from app.db.models import DBBase


class RosterCursor(DBBase, table=True):
    """How far the directory has got in the roster's changes, and where it stopped. Keyed by consumer, as it
    was in BAT: the directory is the one consumer here."""

    consumer: str = sqlmodel.Field(primary_key=True)
    applied_through: int = sqlmodel.Field(default=0)
    """The id of the last change carried out, or deliberately not."""
    stopped_at: int | None = sqlmodel.Field(default=None)
    """The change that failed, which every later one waits behind until it goes through."""
    detail: str | None = sqlmodel.Field(default=None)
    at: datetime.datetime = sqlmodel.Field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC),
        sa_column=sqlalchemy.Column(UTCDateTime, nullable=False),
    )


class DirectoryAudit(DBBase, table=True):
    """One change to a group or an account in LDAP, made by the directory or seen by it. See
    `app.directory.audit`.

    The directory's own writes are logged as it makes them, with the roster change they carry out. A
    change somebody else made is logged when the directory next reads the entry - on LDAP's change
    event for it - with whoever LDAP names as the last to modify the entry.
    """

    id: int | None = sqlmodel.Field(default=None, primary_key=True)
    entry: str = sqlmodel.Field(index=True)
    """The dn of the group or account."""
    attribute: str
    """`member` or `owner` of a group; `name` or `mail` of an account."""
    change: str
    """`added` or `removed` for a group, `changed` for an account."""
    value: str | None = sqlmodel.Field(default=None)
    """The uid added or removed, or the value now. None for a value removed."""
    before: str | None = sqlmodel.Field(default=None)
    """The value before, for an account."""
    by: str | None = sqlmodel.Field(default=None)
    """`directory` for its own writes; otherwise who LDAP names as the last to modify the entry - a uid,
    or a service's dn - or None where it names nobody."""
    roster_change: int | None = sqlmodel.Field(default=None)
    """The roster change the directory carried out, for its own writes."""
    unexpected: bool = sqlmodel.Field(default=False)
    """A change somebody else made to a group the directory writes - what the audit is there to report."""
    settled_how: str | None = sqlmodel.Field(default=None)
    """For an unexpected change: `undone` where the directory put LDAP back, `kept` where the Secretary let it
    stand. None while it is unsettled."""
    settled_by: str | None = sqlmodel.Field(default=None)
    settled_at: datetime.datetime | None = sqlmodel.Field(default=None, sa_column=sqlalchemy.Column(UTCDateTime))
    at: datetime.datetime = sqlmodel.Field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC),
        sa_column=sqlalchemy.Column(UTCDateTime, nullable=False),
    )


class AccountCreated(DBBase, table=True):
    """When an account was made, where LDAP says it wrongly: before May 2009 it gives most accounts the day it
    was moved, `people.NOT_WHEN_MADE`. A row here is answered before what LDAP says (apache/tooling-migration#40).
    Public: Whimsy publishes every account's creation date."""

    uid: str = sqlmodel.Field(primary_key=True)
    stamp: str
    """When the account was made, in LDAP's generalized time (`20060414170210Z`), as `createTimestamp` gives it."""
    source: str
    """Where the date comes from: `whimsy:override-dates` for the ones migration 0003 loaded."""
    note: str | None = sqlmodel.Field(default=None)
    """How it was found, where the source says: an svn revision whose log first names the account, say."""


class PublicComparison(DBBase, table=True):
    """One public file of the directory against Whimsy's copy, as the last comparison found it
    (`app.directory.comparison`). Where the two differ, never what either holds: a path names a uid or a group,
    and a value can be a person's name."""

    name: str = sqlmodel.Field(primary_key=True)
    """The file: `public_ldap_people.json` and the rest."""
    checked_at: datetime.datetime | None = sqlmodel.Field(default=None, sa_column=sqlalchemy.Column(UTCDateTime))
    """When a comparison was last tried, made or not."""
    compared_at: datetime.datetime | None = sqlmodel.Field(default=None, sa_column=sqlalchemy.Column(UTCDateTime))
    """When a comparison was last made; None before the first."""
    failed: str | None = sqlmodel.Field(default=None)
    """Why the last comparison could not be made - the directory's file not built, or Whimsy's not read; None where it
    was made."""
    seen: dict[str, dict[str, str]] = sqlmodel.Field(
        default_factory=dict, sa_column=sqlalchemy.Column(sqlalchemy.JSON, nullable=False)
    )
    """Each place the two differ, as a path (`people/<uid>/name`), with when its pair of values was first seen and when
    it was last seen, in ISO 8601, and a digest of the pair keyed for this process: never a value."""
    agrees_since: datetime.datetime | None = sqlmodel.Field(default=None, sa_column=sqlalchemy.Column(UTCDateTime))
    """Since when no difference has lasted (`comparison.LASTING`); None while one does, or before the first
    comparison."""


class SystemBanner(DBBase, table=True):
    """What an admin last said to every reader of the directory, and whether it is read-only while it says it
    (`app.read_only`). The newest row is the one in force, and a row with no message and `read_only` off clears it.
    Rows are never changed or deleted, so an earlier message can be used again."""

    id: int | None = sqlmodel.Field(default=None, primary_key=True)
    message: str
    read_only: bool = False
    set_by: str
    """The uid of the admin who set it."""
    set_at: datetime.datetime = sqlmodel.Field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC),
        sa_column=sqlalchemy.Column(UTCDateTime, nullable=False),
    )


class SeenGroup(DBBase, table=True):
    """A group the directory watches, as it last read or wrote it (`app.directory.audit`): what the next reading is
    compared with, after a restart too, so that a change made while the directory was stopped is logged. Never shown:
    the uids are a group's people, and the audit log says what changed."""

    dn: str = sqlmodel.Field(primary_key=True)
    members: list[str] = sqlmodel.Field(
        default_factory=list, sa_column=sqlalchemy.Column(sqlalchemy.JSON, nullable=False)
    )
    owners: list[str] = sqlmodel.Field(
        default_factory=list, sa_column=sqlalchemy.Column(sqlalchemy.JSON, nullable=False)
    )


class SeenPerson(DBBase, table=True):
    """An account as the directory last read it (`app.directory.people`): what the next reading is compared with,
    after a restart too. A public name and addresses, so never shown: the audit log says what changed, to the
    Secretary."""

    uid: str = sqlmodel.Field(primary_key=True)
    name: str | None = None
    mail: list[str] = sqlmodel.Field(default_factory=list, sa_column=sqlalchemy.Column(sqlalchemy.JSON, nullable=False))
