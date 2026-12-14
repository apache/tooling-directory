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

"""The directory's client of Secretary records, over HTTP with the directory's JWT (`asfauthz.quart.service_http`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from asfauthz.quart.service_http import RefusedError, Remote, UnavailableError, remote

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["RefusedError", "UnavailableError", "public_names"]


def _secretary_records() -> Remote:
    """Secretary records at its url (`AppConfig.secretary_records`); `UnavailableError` for an instance that names
    none."""
    found = remote("secretary_records")
    if found is None:
        raise UnavailableError("Secretary records' url is not set")
    return found


async def public_names() -> Mapping[str, str]:
    """`GET /api/public-names`: the public name iclas.txt gives each account, by uid. `UnavailableError` where Secretary
    records cannot say - no url for it, its 503, no answer, or an answer its route does not write - and `RefusedError`
    where it refuses the directory."""
    answer = await _secretary_records().get("api", "public-names")
    names = answer.get("public_names") if isinstance(answer, dict) else None
    if not isinstance(names, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in names.items()):
        raise UnavailableError("Secretary records answered public names its route does not write")
    return names
