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

"""The public files, `/public/public_ldap_*.json`, at the paths Whimsy serves them: open to anybody, from any origin,
as Whimsy's `/public/` is. What they hold is `app.directory.public`'s."""

import quart

from app.directory import public

PUBLIC = quart.Blueprint("public", __name__, url_prefix="/public")

CACHED_FOR: int = 300
"""How long a reader may keep a file without asking again, in seconds: a build runs every quarter of an hour."""


def _serve(name: str):
    async def file() -> quart.Response:
        held = public.served(name)
        if held is None:
            response = quart.Response(f"{name} is not built yet\n", 503, content_type="text/plain; charset=utf-8")
        else:
            response = quart.Response(held.content, content_type="application/json")
            response.last_modified = held.changed_at
            response.set_etag(held.etag)
            response.cache_control.public = True
            response.cache_control.max_age = CACHED_FOR
            response = await response.make_conditional(quart.request)
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response

    file.__name__ = name.removesuffix(".json")
    return file


for _name in public.FILES:
    PUBLIC.add_url_rule(f"/{_name}", view_func=_serve(_name), methods=["GET"])
