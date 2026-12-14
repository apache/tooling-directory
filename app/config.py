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

"""The configuration: defaults here, overrides in config.yaml (written by Puppet in production)."""

from __future__ import annotations

import pathlib
from typing import TYPE_CHECKING, cast

import pydantic

if TYPE_CHECKING:
    from asfquart.base import QuartApp


class BaseConfig(pydantic.BaseModel):
    state_dir: str = "./state"
    """The state directory to store persistent data, including the sqlite database."""

    public_url: str = ""
    """The externally reachable base URL of this instance, used to build absolute links in
    outgoing email. Empty yields site-relative links."""

    dev_mode: bool = False
    """Whether the instance runs in dev mode: a banner on every page says it is not connected to
    production data."""

    csp_report_only: bool = False
    """Send the Content Security Policy as `Content-Security-Policy-Report-Only`, so the browser
    blocks nothing and logs what it would have blocked to its own console (see
    `asfauthz.quart.security_headers`). A way back for an operator whose instance the policy breaks, not a
    setting to leave on."""

    @property
    def state_dir_path(self) -> pathlib.Path:
        return pathlib.Path(self.state_dir)


class DBConfig(pydantic.BaseModel):
    sqlite_db_file: str = "directory.db"
    """The filename of the sqlite database file, in the state directory."""


class ServerConfig(pydantic.BaseModel):
    # The default a containerised app needs: bound to the loopback of its own namespace it
    # would be reachable from nothing, including the port publishing it. What it is exposed
    # to is decided by what publishes the port, not here. Operators override it in config.yaml.
    host: str = "0.0.0.0"  # noqa: S104
    port: int = 8080
    certfile: str | None = None
    keyfile: str | None = None
    access_log: str = "-"
    error_log: str = "-"

    @property
    def bind(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def bind_url(self) -> str:
        protocol = "http" if self.keyfile is None else "https"
        return f"{protocol}://{self.host}:{self.port}"


class LoggingConfig(pydantic.BaseModel):
    debug: bool | list[str] = False
    file: str | None = "directory.log"

    @property
    def file_path(self) -> pathlib.Path | None:
        return pathlib.Path(self.file) if self.file is not None else None


class SMTPConfig(pydantic.BaseModel):
    """Where outgoing mail goes.

    No default host: an instance that says nothing about mail sends none, rather than reaching
    for the Foundation's relay because nobody said not to. See `AppConfig.smtp`.
    """

    host: str
    port: int = 587


class PubSubConfig(pydantic.BaseModel):
    """The ASF's pubsub, where the directory hears the roster's changes and LDAP's (`app.tasks`)."""

    url: str
    user: str
    passwd: str


class LDAPConfig(pydantic.BaseModel):
    uri: str
    binddn: str
    bindpw: str


class ServiceConfig(pydantic.BaseModel):
    """A service the directory asks, or that asks it, by where it answers."""

    url: str
    """Where the service answers over HTTP, `https://host[:port]` with no path. Each request presents a JWT
    signed as the calling service, and the directory checks a caller's keys at this url too
    (`asfauthz.quart.service_callers`). Plain `http` only to a loopback address (`127.0.0.1`, `[::1]`), for
    development and tests: elsewhere only TLS proves who answers (`asfauthz.quart.service_settings.origin`)."""

    @pydantic.field_validator("url")
    @classmethod
    def _an_origin(cls, url: str) -> str:
        from asfauthz.quart.service_settings import origin  # see setup_app_config, on importing it here

        return origin(url)


class WhimsyConfig(pydantic.BaseModel):
    """Whimsy, whose public files the directory's are compared with (`app.directory.comparison`)."""

    url: str
    """Where Whimsy serves `/public/`, `https://host` with no path: `https://whimsy.apache.org`."""

    @pydantic.field_validator("url")
    @classmethod
    def _an_origin(cls, url: str) -> str:
        """https, or plain http to a loopback address alone (`asfauthz.quart.service_settings.origin`)."""
        from asfauthz.quart.service_settings import origin  # see setup_app_config, on importing it here

        return origin(url)


class AgendaConfig(ServiceConfig):
    public_url: str | None = None
    """Where readers reach BAT, `https://host` - not `url`, which is where this service asks it and may be a
    loopback address. A person on the directory's pages links to their profile there; None, and nobody is linked."""

    @pydantic.field_validator("public_url")
    @classmethod
    def _an_https_origin(cls, url: str | None) -> str | None:
        from asfauthz.quart.service_settings import origin  # see setup_app_config, on importing it here

        if url is None:
            return None
        checked = origin(url)
        if not checked.startswith("https://"):
            raise ValueError(f"{url!r} is not https: it is linked from the directory's pages, which are")
        return checked


class RosterConfig(ServiceConfig):
    of_record: bool = False
    """Whether the roster record is the thing of record, as the roster's own `roster.of_record` says - set the two
    together. Off, a change somebody makes round the directory to a PMC's group is the files' business, and the
    audit does not take it for unexpected (`app.directory.audit`)."""


class AppConfig(pydantic.BaseModel):
    # an error names the field and why, not the value: a url may hold a password, and the error reaches the log
    model_config = pydantic.ConfigDict(hide_input_in_errors=True)

    base: BaseConfig = BaseConfig()
    db: DBConfig = DBConfig()
    server: ServerConfig = ServerConfig()
    smtp: SMTPConfig | None = None
    """where outgoing mail goes, or None to send none

    Absent rather than defaulted: in BAT the default was once the Foundation's own relay, so
    every instance that had not been told otherwise - a fresh checkout, the end-to-end harness,
    a preview - addressed real mail to real people. Here the mail would go to the people the
    directory lists, which is a worse place to make that mistake."""
    logging: LoggingConfig = LoggingConfig()
    pubsub: PubSubConfig | None = None
    ldap: LDAPConfig | None = None
    """LDAP, which the directory reads and writes; None for an instance with none, which reads nothing."""
    agenda: AgendaConfig
    """Where BAT core answers: its keys are read there to check the JWTs it signs."""
    roster: RosterConfig
    """Where the roster answers: the directory reads its change log, its record and its bodies there
    (`app.roster.client`), and checks the JWTs it signs against its keys."""
    whimsy: WhimsyConfig | None = None
    """Where Whimsy serves its public files: after each build the directory compares its own with them
    (`app.directory.comparison`). None, and nothing is compared."""
    secretary_records: ServiceConfig | None = None
    """Where Secretary records answers: the directory reads every account's public name there, for the public people
    file (`app.secretary_records.client`). None, and that file is not built."""

    def is_smtp_configured(self) -> bool:
        return self.smtp is not None

    def is_pubsub_configured(self) -> bool:
        return self.pubsub is not None

    def is_ldap_configured(self) -> bool:
        return self.ldap is not None

    # What the shared modules read of a service's configuration (`asfauthz.quart.service_settings.Settings`). This
    # process is the directory, and runs nothing but the directory.

    def runs_here(self, module: str) -> bool:
        del module  # every module of this process is the directory's
        return True

    def identity_of(self, module: str) -> str:
        del module  # every module of this process is the directory's
        return self.identity

    @property
    def identity(self) -> str:
        from asfauthz.service_identity import names

        return names.DIRECTORY

    def hosted(self) -> list[str]:
        return [self.identity]

    def service_url(self, section: str) -> str | None:
        """Where BAT core (`agenda`), the roster or Secretary records answer; None for any other service, which the
        directory does not ask."""
        urls = {"agenda": self.agenda.url, "roster": self.roster.url}
        if self.secretary_records is not None:
            urls["secretary_records"] = self.secretary_records.url
        return urls.get(section)

    @property
    def state_dir_path(self) -> pathlib.Path:
        return self.base.state_dir_path

    @property
    def public_url(self) -> str:
        return self.base.public_url


def load_app_config(cfg_path: pathlib.Path) -> AppConfig:
    import yaml

    if not cfg_path.exists():
        raise RuntimeError(f"Config file {cfg_path} does not exist")

    return AppConfig.model_validate(yaml.safe_load(cfg_path.read_text()) or {})


# `asfauthz.quart.service_settings` is imported inside each function that uses it, not at the top, in the style of
# BAT's app/config.py. The service's start script runs this file as a script (`python3 app/config.py --bind`), which
# reads it on every load: the urls it cannot leave out go through `ServiceConfig.url` (tests/test_config_script.py).
def setup_app_config(quart_app: QuartApp, app_config: AppConfig) -> None:
    from asfauthz.quart import service_settings

    quart_app.extensions[service_settings.EXTENSION] = app_config


def get() -> AppConfig:
    from asfauthz.quart import service_settings

    return cast("AppConfig", service_settings.get())


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", action="store_true")
    parser.add_argument("--access-log", action="store_true")
    parser.add_argument("--error-log", action="store_true")
    parser.add_argument("--pid-file", action="store_true")
    args = parser.parse_args(sys.argv[1:])

    config = load_app_config(pathlib.Path("config.yaml"))
    if args.bind:
        print(config.server.bind)
    if args.access_log:
        print(config.server.access_log)
    if args.error_log:
        print(config.server.error_log)
    if args.pid_file:
        print(config.base.state_dir_path / "directory.pid")
