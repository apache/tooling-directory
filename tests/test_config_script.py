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

"""`app/config.py` run as a script, as scripts/run.sh runs it to read the bind address, the access log and the pid
file before the server starts: `python3 app/config.py --bind`. Run so, `app` is no package it can import, and the
urls it cannot leave out are read through asfauthz (`ServiceConfig.url`)."""

import pathlib
import subprocess
import sys

import pytest

CONFIG = pathlib.Path(__file__).resolve().parent.parent / "app" / "config.py"


@pytest.mark.parametrize(
    ("flag", "printed"),
    [
        ("--bind", "0.0.0.0:8080"),
        ("--access-log", "-"),
        ("--error-log", "-"),
        ("--pid-file", "{state}/directory.pid"),
    ],
)
def test_run_sh_reads_the_configuration_with_the_file_run_as_a_script(tmp_path, flag, printed) -> None:
    (tmp_path / "config.yaml").write_text(
        f"base:\n  state_dir: {tmp_path / 'state'}\n"
        "agenda:\n  url: https://agenda.example\nroster:\n  url: https://roster.example\n"
    )

    result = subprocess.run(
        [sys.executable, str(CONFIG), flag], cwd=tmp_path, capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == printed.format(state=tmp_path / "state")
