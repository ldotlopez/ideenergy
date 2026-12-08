# Copyright (C) 2021-2026 Luis López <luis@cuarentaydos.com>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301,
# USA.

"""Measure how i-DE sessions expire and write a report.

It never reads the meter: that endpoint can get the account blocked.
"""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .client import Client, RequestFailedError
from .endpoints import _BASE_URL, _REST_BASE_URL

LOGGER = logging.getLogger(__name__)

# Only these fields are kept, and only if they are text: 'total' is also the
# consumption total, as a number
_PLAIN_FIELDS = frozenset(
    {
        "aviso",
        "captcha",
        "code",
        "descripcion",
        "error",
        "message",
        "resultado",
        "success",
        "total",
    }
)
_MAX_LIST_ITEMS = 3
_MAX_TEXT = 300
_MAX_KEEPALIVE_FAILURES = 3


def _mask(text: str, secrets: Sequence[str]) -> str:
    for secret in filter(None, secrets):
        text = text.replace(secret, "<secret>")
    # Document, contract, phone and similar numbers
    return re.sub(r"\d{6,}", "<number>", text)


def _redact_value(value: Any, field: str, secrets: Sequence[str]) -> Any:
    if isinstance(value, dict):
        return {k: _redact_value(v, k, secrets) for k, v in value.items()}

    if isinstance(value, list):
        ret = [_redact_value(x, field, secrets) for x in value[:_MAX_LIST_ITEMS]]
        if len(value) > _MAX_LIST_ITEMS:
            ret.append(f"<{len(value) - _MAX_LIST_ITEMS} more>")
        return ret

    # An empty string is meaningful: it is how 'usSes' says there is no session
    if value is None or value == "" or isinstance(value, bool):
        return value

    if field in _PLAIN_FIELDS and isinstance(value, str):
        return _mask(value, secrets)

    return "<redacted>"


def redact(body: bytes, secrets: Sequence[str] = ()) -> Any:
    """Make a response body safe to share, keeping its shape."""
    text = body.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        return _mask(text[:_MAX_TEXT], secrets)

    return _redact_value(data, "", secrets)


@dataclass(frozen=True)
class Exchange:
    method: str
    url: str
    status: int | None
    body: Any
    error: str | None = None


class RecordingClient(Client):
    """Client that reports every request and response, redacted."""

    def __init__(
        self, *args, on_exchange: Callable[[Exchange], None], **kwargs
    ) -> None:
        super().__init__(*args, **kwargs)
        self._on_exchange = on_exchange

    async def request_bytes(self, method: str, url: str, **kwargs) -> bytes:
        secrets = (self.username, self.password)
        safe_url = _mask(url.removeprefix(_REST_BASE_URL), secrets)

        try:
            body = await super().request_bytes(method, url, **kwargs)

        except RequestFailedError as e:
            content = redact(await e.response.read(), secrets)
            self._on_exchange(Exchange(method, safe_url, e.response.status, content))
            raise

        except Exception as e:
            self._on_exchange(
                Exchange(method, safe_url, None, None, error=type(e).__name__)
            )
            raise

        # The front page says nothing about the session
        content = None if url == _BASE_URL else redact(body, secrets)
        self._on_exchange(Exchange(method, safe_url, 200, content))
        return body


@dataclass(frozen=True)
class Check:
    time: str
    scenario: str
    session: str
    minutes_since_login: float
    minutes_idle: float
    request: str
    status: int | None
    result: str


class ProbeAbortedError(Exception):
    pass


class Report:
    """Collect results, saving them as they arrive: runs last for hours."""

    def __init__(
        self, directory: Path, clock: Callable[[], datetime] | None = None
    ) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.log_path = directory / "requests.jsonl"
        self.report_path = directory / "report.md"
        self.clock = clock or (lambda: datetime.now(UTC))
        self.status = "interrupted"
        self.context = ""
        # HTTP status of the latest request, None if there was no response
        self.last_status: int | None = None
        self._started = self.clock()
        self._checks: list[Check] = []
        self._responses: dict[str, None] = {}

    def _log(self, kind: str, data: dict[str, Any]) -> None:
        entry = {"ts": self.clock().isoformat(), "kind": kind, "context": self.context}
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry | data, ensure_ascii=False) + "\n")

    def add_exchange(self, exchange: Exchange) -> None:
        self._log("exchange", asdict(exchange))
        self.last_status = exchange.status

        status = exchange.error or exchange.status
        body = json.dumps(exchange.body, ensure_ascii=False)
        self._responses[
            f"- `{exchange.method} {exchange.url}` → {status}: `{body[:_MAX_TEXT]}`"
        ] = None

    def add_check(self, check: Check) -> None:
        LOGGER.info(
            f"{check.session}: {check.request} after "
            f"{check.minutes_idle:g} idle minutes: {check.result}"
        )
        self._checks.append(check)
        self._log("check", asdict(check))
        self.save()

    def save(self) -> None:
        lines = [
            "# i-DE session report",
            "",
            f"- Started: {self._started.isoformat(timespec='seconds')}",
            f"- Updated: {self.clock().isoformat(timespec='seconds')}",
            f"- Status: {self.status}",
            "",
            "## Checks",
            "",
            "| Time (UTC) | Scenario | Session | Since login (min) | Idle (min) "
            "| Request | HTTP | Result |",
            "|---|---|---|---|---|---|---|---|",
        ]
        lines += [
            f"| {x.time} | {x.scenario} | {x.session} | {x.minutes_since_login:g} "
            f"| {x.minutes_idle:g} | {x.request} | {x.status or '-'} | {x.result} |"
            for x in self._checks
        ]
        lines += ["", "## Distinct responses (redacted)", "", *self._responses]
        self.report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


SessionFactory = Callable[[], AbstractAsyncContextManager[Client]]
Sleep = Callable[[float], Awaitable[None]]


class _Session:
    """One logged in session and the time elapsed on it."""

    def __init__(
        self, client: Client, report: Report, scenario: str, name: str
    ) -> None:
        self.client = client
        self.report = report
        self.scenario = scenario
        self.name = name
        self._login_at = self._last_request_at = report.clock()

    async def login(self) -> None:
        async def fn() -> str:
            await self.client.login()
            return "ok"

        result = await self._check("login", fn)
        if result != "ok":
            # Never retry: this may be a two-factor authentication request
            raise ProbeAbortedError(
                f"login failed in {self.name} "
                f"(HTTP {self.report.last_status or '-'}, {result}), "
                "check for a two-factor authentication request"
            )

        self._login_at = self._last_request_at = self.report.clock()

    async def _check(self, request: str, fn: Callable[[], Awaitable[str]]) -> str:
        self.report.context = f"{self.name}: {request}"
        self.report.last_status = None
        now = self.report.clock()
        idle = (now - self._last_request_at).total_seconds() / 60

        try:
            result = await fn()
        except Exception as e:
            # Don't include the message: it may carry personal data
            result = f"error: {type(e).__name__}"

        self._last_request_at = self.report.clock()
        self.report.add_check(
            Check(
                time=now.isoformat(timespec="seconds"),
                scenario=self.scenario,
                session=self.name,
                minutes_since_login=round(
                    (now - self._login_at).total_seconds() / 60, 1
                ),
                minutes_idle=round(idle, 1),
                request=request,
                status=self.report.last_status,
                result=result,
            )
        )
        return result

    async def data(self) -> str:
        async def fn() -> str:
            await self.client.get_historical_consumption()
            return "ok"

        return await self._check("data", fn)

    async def keepalive(self) -> str:
        async def fn() -> str:
            response = await self.client.renew_session()
            match response.get("usSes") if isinstance(response, dict) else None:
                case "":
                    return "no session"
                case str():
                    return "alive"
                case _:
                    return "unrecognised response"

        return await self._check("keepalive", fn)

    async def baseline(self) -> None:
        """Record how a live session answers, and make sure data works."""
        if await self.data() != "ok":
            raise ProbeAbortedError(
                f"data request failed right after login in {self.name}"
            )
        await self.keepalive()


async def probe_idle(
    new_client: SessionFactory,
    report: Report,
    waits: Sequence[float],
    sleep: Sleep = asyncio.sleep,
) -> None:
    """One new session for each wait, so that no request extends another."""
    for minutes in waits:
        name = f"idle-{minutes:g}"
        async with new_client() as client:
            session = _Session(client, report, "idle", name)
            await session.login()
            await session.baseline()

            LOGGER.info(f"{name}: waiting {minutes:g} minutes")
            await sleep(minutes * 60)

            # Data first: the keepalive could extend the session
            await session.data()
            await session.keepalive()


async def probe_keepalive(
    new_client: SessionFactory,
    report: Report,
    interval: float,
    hours: float,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """Keep one session open calling the keepalive every ``interval`` minutes."""
    async with new_client() as client:
        session = _Session(client, report, "keepalive", f"keepalive-{interval:g}")
        await session.login()
        await session.baseline()

        failures = 0
        for _ in range(max(1, round(hours * 60 / interval))):
            await sleep(interval * 60)
            result = await session.keepalive()
            if result == "no session":
                break

            # i-DE has transient errors: don't give up on the first one
            failures = 0 if result == "alive" else failures + 1
            if failures >= _MAX_KEEPALIVE_FAILURES:
                break

        await session.data()
