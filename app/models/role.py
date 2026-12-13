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

"""The roles a signed-in person can hold here: the shared vocabulary (`asfauthz.roles.Role`), of which the
directory gives two (`app.directory.roles`)."""

from __future__ import annotations

from asfauthz.roles import Role

__all__ = ["AUDIT_ROLES", "DOCUMENTATION_ROLES", "EDITOR_ROLES", "Role"]


EDITOR_ROLES: tuple[Role, ...] = (Role.SECRETARY,)
"""The roles that may see and change the directory: it holds personal data, so reading is theirs
alone. Admin is not among them: an admin reads the audit log and the checks (`AUDIT_ROLES`), and the pages
show them no names.
A stand-in until the directory's access rules are decided (apache/tooling-migration, target-architecture)."""

AUDIT_ROLES: tuple[Role, ...] = (*EDITOR_ROLES, Role.ADMIN)
"""Who may read the audit log of LDAP and the two checks, as their routes allow (`app/directory/api/`): the Secretary,
and an admin, since the audit log is how a change made round the directory is found and settled (AGENTS.md)."""

DOCUMENTATION_ROLES: tuple[Role, ...] = (*EDITOR_ROLES, Role.ADMIN)
"""Who may read the documentation page: the route asks it, and the sidebar asks it before offering the link."""
