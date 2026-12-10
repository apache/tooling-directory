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

import asfquart.session
import pytest

from app import access
from app.models.role import Role
from tests.fakes.cases import holding


def _session(uid: str, *, committees: list[str] | None = None, is_root: bool = False, e2e_roles=None):
    raw = {"uid": uid, "pmcs": committees or [], "isRoot": is_root}
    if e2e_roles is not None:
        raw["metadata"] = {access.E2E_ROLES_KEY: e2e_roles}
    return asfquart.session.ClientSession(raw)


@pytest.fixture
def read(monkeypatch) -> None:
    """The roles as the directory read them last: ada the Secretary, bob an admin."""
    holding(monkeypatch, admins=("bob",), secretaries=("ada",))


@pytest.mark.parametrize(("uid", "role"), [("ada", Role.SECRETARY), ("bob", Role.ADMIN)])
def test_a_uid_the_directory_read_holds_its_role_and_no_other(app, read, uid, role):
    assert access.roles_of(_session(uid)) == {role}


def test_a_uid_the_directory_did_not_read_holds_nothing(app, read):
    assert access.roles_of(_session("zed")) == frozenset()


def test_what_the_session_says_of_tooling_and_root_grants_nothing(app, read):
    """An admin is a member of LDAP's `cn=tooling` or `cn=infrastructure-root`, as the directory reads them, and not
    whoever the session names a member of the PMC or root."""
    assert access.roles_of(_session("zed", committees=["tooling"])) == frozenset()
    assert access.roles_of(_session("zed", is_root=True)) == frozenset()


def test_the_test_login_grants_nothing_unless_e2e_is_on(app, monkeypatch):
    monkeypatch.delenv("DIRECTORY_E2E", raising=False)
    assert access.roles_of(_session("zed", e2e_roles=["secretary"])) == frozenset()

    monkeypatch.setenv("DIRECTORY_E2E", "1")
    assert access.roles_of(_session("zed", e2e_roles=["secretary"])) == {Role.SECRETARY}


def test_a_name_that_is_not_a_role_the_directory_gives_is_ignored(app, monkeypatch):
    monkeypatch.setenv("DIRECTORY_E2E", "1")
    assert access.roles_of(_session("zed", e2e_roles=["director", "nobody", "admin"])) == {Role.ADMIN}


def test_the_refusal_names_every_role_that_would_have_done():
    assert (
        access.role_refusal([Role.SECRETARY], "edit the directory")
        == "Only users with role 'secretary' can edit the directory"
    )
    assert (
        access.role_refusal([Role.SECRETARY, Role.ADMIN], "look")
        == "Only users with role 'secretary' or 'admin' can look"
    )


def test_require_role_wants_at_least_one_role():
    with pytest.raises(ValueError, match="at least one role"):
        access.require_role(to="do anything")
