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

"""The roster's alias table, for every directory that runs without a roster to ask: the tests, the behaviour record
and the e2e server. `aliases.yaml` here is a copy of the roster's `app/models/data/aliases.yaml`, which the roster
answers at `GET /api/roster/aliases` (apache/tooling-migration#82); `.github/workflows/aliases.yml` fails when the two
differ."""

from __future__ import annotations

import json
import pathlib
from typing import Any, Final

import yaml

FIXTURE: Final = pathlib.Path(__file__).with_name("aliases.yaml")

KEPT: Final = "aliases.json"
"""The file in the state directory where the directory keeps the last table the roster answered."""


SECTIONS: Final = ("committees", "offices", "tlps")


def table() -> dict[str, Any]:
    """The table as the roster's route answers it: the file's three sections and nothing else of it, read as YAML
    reads them."""
    read = yaml.safe_load(FIXTURE.read_text("utf-8"))
    return {section: read[section] for section in SECTIONS}


def keep_in(state_dir: pathlib.Path) -> None:
    """Put the table in `state_dir` as the directory keeps it, so that one that cannot reach the roster has it."""
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / KEPT).write_text(json.dumps(table()), "utf-8")
