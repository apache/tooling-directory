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

"""The JSON API, on the shared `API` blueprint (`asfauthz.quart.api`), under /api: the routes the Svelte islands
talk to, and the directory's own (`app.directory.api`). The blueprint's guard comes with it - a session, or a JWT
of a service a route names - and so do its answers to an error, as plain text.

This blueprint grants no cross-origin access, and needs none: the app's own frontend is served from this origin.
"""

from asfauthz.quart.api import API as API

from app.directory import api as directory

from . import routes

__all__ = ["API", "directory", "routes"]
