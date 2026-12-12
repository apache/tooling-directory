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

import ipaddress
import pathlib
import re
import urllib.parse
from typing import TYPE_CHECKING, Final, cast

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
    development and tests: elsewhere only TLS proves who answers."""

    @pydantic.field_validator("url")
    @classmethod
    def _an_origin(cls, url: str) -> str:
        return _origin(url)


# a DNS label: letters, digits and hyphens, not at either end
_LABEL: Final[re.Pattern[str]] = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")

_PORTS: Final[range] = range(1, 65536)


def _origin(url: str) -> str:
    """`url` as `scheme://host[:port]`, rebuilt from what it was read as; a ValueError for anything else."""
    if any(character.isspace() for character in url):
        raise ValueError(f"{url!r} holds whitespace")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"{url!r} is not an http or https url with a host")
    if "@" in parts.netloc:
        raise ValueError(f"{url!r} holds a credential, which no request sends in its url")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ValueError(f"{url!r} is more than a scheme, a host and a port: each request names its route's path")
    port = _port(url, parts.netloc)
    host = _host(url, parts.hostname)
    if parts.scheme == "http" and not _loopback(host):
        # a service's keys are read at its url (`asfauthz.quart.service_callers`), and only TLS proves that what answers
        # there is the service: over plain HTTP, whoever answers for the name could publish keys of their own
        raise ValueError(f"{url!r} is plain http to a host that is not a loopback address: use https")
    return f"{parts.scheme}://{host}" + ("" if port is None else f":{port}")


def _loopback(host: str) -> bool:
    """Whether `host`, as `_host` writes it, is a loopback address: an IP address, which no lookup can send
    elsewhere - not `localhost`, a name the resolver looks up, which can reach DNS."""
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _host(url: str, hostname: str) -> str:
    """An IP address, bracketed where it is IPv6, or a name made of DNS labels."""
    if "%" not in hostname:
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            pass
        else:
            return f"[{address.compressed}]" if isinstance(address, ipaddress.IPv6Address) else address.compressed
        labels = hostname.split(".")
        if all(_LABEL.fullmatch(label) for label in labels) and not labels[-1].isdigit():
            return hostname
    raise ValueError(f"{url!r} names no host: an IP address, or a name of letters, digits, hyphens and dots")


def _port(url: str, netloc: str) -> int | None:
    """The port after the host, None where there is no colon; a ValueError for a colon with no port from 1 to
    65535 after it."""
    after_host = netloc.rpartition("]")[2] if netloc.startswith("[") else netloc
    if ":" not in after_host:
        return None
    text = after_host.rpartition(":")[2]
    if not (text.isascii() and text.isdigit() and int(text) in _PORTS):
        raise ValueError(f"{url!r} has no port from 1 to 65535 after its colon")
    return int(text)


class RosterConfig(ServiceConfig):
    of_record: bool = False
    """Whether the roster record is the thing of record, as the roster's own `roster.of_record` says - set the two
    together. Off, a change somebody makes round the directory to a PMC's group is the files' business, and the
    audit does not take it for unexpected (`app.directory.audit`)."""


class AppConfig(pydantic.BaseModel):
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
    agenda: ServiceConfig
    """Where BAT core answers: its keys are read there to check the JWTs it signs."""
    roster: RosterConfig
    """Where the roster answers: the directory reads its change log, its record and its bodies there
    (`app.roster.client`), and checks the JWTs it signs against its keys."""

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
        """Where BAT core (`agenda`) or the roster answer; None for any other service, which the directory does not
        ask."""
        return {"agenda": self.agenda.url, "roster": self.roster.url}.get(section)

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


# `asfauthz.quart.service_settings` is imported inside each function, not at the top: the service's start script
# runs this file as a script (`python3 app/config.py --bind`), which needs none of it.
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
