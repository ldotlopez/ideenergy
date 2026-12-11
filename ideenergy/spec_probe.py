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

"""Check the live i-DE API against the spec in spec.py.

One login, then each endpoint once, through the library's own methods so that
the parsers are checked too. Responses are kept in memory only: the report holds
field names and types, never values.

Endpoints that contact the meter are skipped unless asked for: they are slow and
can get the account blocked.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .client import Client, RequestFailedError
from .endpoints import _LOGIN_ENDPOINT
from .spec import SPECS, Finding, find_spec, validate


@dataclass(frozen=True)
class Exchange:
    """One JSON request. ``data`` is never written anywhere."""

    method: str
    url: str
    status: int | None
    data: Any = None
    error: str | None = None


class CapturingClient(Client):
    """Client that keeps every JSON response in memory.

    Waits ``delay`` seconds before each request other than the login, to go easy
    on the API.
    """

    def __init__(
        self,
        *args,
        delay: float = 0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.exchanges: list[Exchange] = []
        self._delay = delay
        self._sleep = sleep

    async def request_json(
        self, method: str, url: str, encoding: str = "utf-8", **kwargs
    ) -> dict[Any, Any]:
        if self._delay and url != _LOGIN_ENDPOINT:
            await self._sleep(self._delay)

        try:
            data = await super().request_json(method, url, encoding=encoding, **kwargs)
        except RequestFailedError as e:
            self.exchanges.append(Exchange(method, url, e.response.status))
            raise
        except Exception as e:
            # i.e. a body that is not JSON
            self.exchanges.append(Exchange(method, url, None, error=type(e).__name__))
            raise

        self.exchanges.append(Exchange(method, url, 200, data))
        return data


@dataclass(frozen=True)
class EndpointCheck:
    endpoint: str
    status: int | None
    result: str
    findings: tuple[Finding, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.findings and (
            self.result == "ok" or self.result.startswith("expected")
        )


@dataclass(frozen=True)
class Step:
    """A library call and the requests it made."""

    call: str
    outcome: str
    checks: tuple[EndpointCheck, ...]

    @property
    def ok(self) -> bool:
        if not all(x.ok for x in self.checks):
            return False
        # A call that fails because of an expected answer is fine
        expected = bool(self.checks) and self.checks[-1].result.startswith("expected")
        return self.outcome == "ok" or expected


@dataclass
class SpecReport:
    steps: list[Step] = field(default_factory=list)
    aborted: str | None = None

    @property
    def ok(self) -> bool:
        return self.aborted is None and all(x.ok for x in self.steps)

    @property
    def checked(self) -> set[str]:
        return {c.endpoint for s in self.steps for c in s.checks}


def check_exchange(exchange: Exchange) -> EndpointCheck:
    spec = find_spec(exchange.method, exchange.url)
    if spec is None:
        # The URL may carry a contract number: don't show it
        return EndpointCheck("(no spec)", exchange.status, "no spec for this request")

    if exchange.status is None:
        return EndpointCheck(spec.name, None, f"error: {exchange.error}")

    if exchange.status != 200:
        reason = spec.expected_failures.get(exchange.status)
        result = f"expected: {reason}" if reason else "unexpected HTTP status"
        return EndpointCheck(spec.name, exchange.status, result)

    findings = tuple(validate(exchange.data, spec.response))
    return EndpointCheck(spec.name, 200, "ok", findings)


async def probe_spec(
    client: CapturingClient,
    *,
    contract: str | None = None,
    include_meter: bool = False,
) -> SpecReport:
    """Check every endpoint once.

    ``client`` must have no contract: listing the contracts seems to undo the
    selection, so they are listed before selecting one (2026-12-11).
    """
    report = SpecReport()

    async def step(call: str, fn: Callable[[], Awaitable[Any]]) -> tuple[bool, Any]:
        first = len(client.exchanges)
        try:
            value = await fn()
        except Exception as e:
            # Not the message: it may carry personal data
            outcome, value = f"error: {type(e).__name__}", None
        else:
            outcome = "ok"
        checks = tuple(check_exchange(x) for x in client.exchanges[first:])
        report.steps.append(Step(call, outcome, checks))
        return outcome == "ok", value

    logged, _ = await step("login", client.login)
    if not logged:
        # Never retry: it may be a two-factor authentication request
        status = client.exchanges[-1].status if client.exchanges else None
        report.aborted = (
            f"login failed (HTTP {status or '-'}), "
            "check for a two-factor authentication request"
        )
        return report

    await step("renew_session", client.renew_session)
    _, contracts = await step("get_contracts", client.get_contracts)
    if contract is None and contracts:
        contract = str(contracts[0].get("codContrato", ""))
    if contract:
        await step("select_contract", lambda: client.select_contract(contract))

    await step("get_contract_details", client.get_contract_details)
    await step("get_historical_consumption", client.get_historical_consumption)
    await step("get_historical_generation", client.get_historical_generation)
    await step("get_historical_power_demand", client.get_historical_power_demand)

    if include_meter:
        await step("is_icp_ready", client.is_icp_ready)
        await step("get_in_progress_consumption", client.get_in_progress_consumption)
        # Last: it is the slowest and the one that fails most
        await step("get_measure", client.get_measure)

    return report


def render_report(report: SpecReport, *, started: str) -> str:
    result = (
        f"aborted: {report.aborted}"
        if report.aborted
        else "matches the spec" if report.ok else "differences found"
    )
    lines = [
        "# i-DE API spec check",
        "",
        f"- Started: {started}",
        f"- Result: {result}",
        "",
        "## Requests",
        "",
        "| Library call | Endpoint | HTTP | Result | Differences |",
        "|---|---|---|---|---|",
    ]
    for step in report.steps:
        if not step.checks:
            lines.append(f"| {step.call} | - | - | {step.outcome} | - |")
        for check in step.checks:
            lines.append(
                f"| {step.call} | {check.endpoint} | {check.status or '-'} "
                f"| {check.result} | {len(check.findings) or '-'} |"
            )

    lines += ["", "## Library calls", "", "| Call | Result |", "|---|---|"]
    lines += [f"| {x.call} | {x.outcome} |" for x in report.steps]

    differences = [
        f"- **{c.endpoint}** `{f.path}`: {f.kind}"
        + (f" ({f.detail})" if f.detail else "")
        for s in report.steps
        for c in s.checks
        for f in c.findings
    ]
    lines += ["", "## Differences", "", *(differences or ["None."])]

    not_checked = [
        f"- {x.name}" + (" (contacts the meter)" if x.contacts_meter else "")
        for x in SPECS
        if x.name not in report.checked
    ]
    lines += ["", "## Not checked", "", *(not_checked or ["None."])]

    return "\n".join(lines) + "\n"
