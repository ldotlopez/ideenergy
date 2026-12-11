#!/usr/bin/env python3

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

import argparse
import asyncio
import logging
import os
import pprint
import sys
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import dotenv

from . import (
    LOCAL_TZ,
    Client,
    InvalidTwoFactorCodeError,
    RequestFailedError,
    TwoFactorChallenge,
    TwoFactorRequiredError,
    UserExpiredError,
)
from .session_probe import (
    ProbeAbortedError,
    RecordingClient,
    Report,
    probe_keepalive,
    probe_lifetime,
)
from .spec_probe import CapturingClient, probe_spec, render_report


def parse_local_datetime(value: str) -> datetime:
    """Parse an ISO datetime; naive values are taken as Europe/Madrid time."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LOCAL_TZ)
    return dt


def positive_float(value: str) -> float:
    number = float(value)
    if not number > 0:
        raise argparse.ArgumentTypeError(f"must be positive: {value}")
    return number


def build_arg_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("-u", "--username", required=False)
    parser.add_argument("-p", "--password", required=False)
    parser.add_argument(
        "--user-token",
        help="Log in with this user token instead of the password"
        " (default: $I_DE_ENERGY_USER_TOKEN)",
    )
    parser.add_argument(
        "--print-user-token",
        action="store_true",
        help="Print the user token to stderr at the end, to reuse it with"
        " --user-token. It is a secret, like the password",
    )
    # parser.add_argument("--credentials", required=False)
    parser.add_argument("--trace-http-requests", required=False, action="store_true")
    parser.add_argument("--retries", type=int, default=1)

    parser.add_argument("--contract")
    parser.add_argument("--list-contracts", action="store_true")
    parser.add_argument("--get-measure", action="store_true")
    parser.add_argument("--get-historical-consumption", action="store_true")
    parser.add_argument("--get-historical-generation", action="store_true")
    parser.add_argument("--get-historical-power-demand", action="store_true")
    parser.add_argument("--get-in-progress-consumption", action="store_true")
    parser.add_argument("--start", type=parse_local_datetime)
    parser.add_argument("--end", type=parse_local_datetime)

    parser.add_argument(
        "--check-auth-validity",
        nargs="?",
        const="all",
        choices=["lifetime", "keepalive", "all"],
        help="Measure how sessions expire and write a report. Runs for hours,"
        " one login per scenario",
    )
    parser.add_argument(
        "--step-minutes",
        type=positive_float,
        default=3,
        help="lifetime: the waits between requests grow by this (default: 3)",
    )
    parser.add_argument(
        "--precision-minutes",
        type=positive_float,
        default=1.5,
        help="keepalive: the waits between calls grow by this (default: 1.5)",
    )
    parser.add_argument(
        "--lifetime-minutes",
        type=positive_float,
        help="keepalive: session lifetime to start from. With 'all', taken from"
        " the lifetime scenario",
    )
    parser.add_argument(
        "--max-wait-minutes",
        type=positive_float,
        default=60,
        help="Give up when a wait would be longer than this (default: 60)",
    )
    parser.add_argument(
        "--check-spec",
        action="store_true",
        help="Check the API against the spec and write a report. One login",
    )
    parser.add_argument(
        "--include-meter",
        action="store_true",
        help="With --check-spec, also check the endpoints that contact the meter."
        " Slow, and can get the account blocked",
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        default=15,
        help="With --check-spec, seconds to wait before each request other than"
        " the login (default: 15)",
    )
    parser.add_argument(
        "--report-directory",
        type=Path,
        help="Where to write the report"
        " (default: ./session-report-<date> or ./spec-report-<date>)",
    )

    return parser


async def complete_two_factor(
    client: Client,
    challenge: TwoFactorChallenge,
    prompt: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> bool:
    """Walk the user through the SMS login. True when the client is logged in.

    Nothing is sent without the user asking for it: each SMS and each code
    check is one explicit answer.
    """
    out(f"i-DE asks for a code sent by SMS to {challenge.masked_phone}.")
    if prompt("Send the SMS now? [y/N] ").strip().lower() not in ("y", "yes"):
        return False

    challenge = await client.request_two_factor_code(challenge)
    while True:
        code = prompt("SMS code (empty to resend, 'q' to quit): ").strip()
        if code.lower() == "q":
            return False
        if not code:
            challenge = await client.request_two_factor_code(challenge)
            out("SMS sent again.")
            continue

        try:
            await client.submit_two_factor_code(code)
        except ValueError as e:
            out(str(e))
            continue
        except InvalidTwoFactorCodeError as e:
            left = e.attempts_left
            out(f"Wrong code ({'unknown' if left is None else left} attempts left).")
            if left == 0:
                return False
            continue

        out("Two-factor authentication completed.")
        return True


async def check_auth_validity(
    args: argparse.Namespace,
    username: str,
    password: str,
    trace_config: aiohttp.TraceConfig,
) -> int:
    directory = args.report_directory or Path(
        f"session-report-{datetime.now():%Y%m%d-%H%M%S}"
    )
    report = Report(directory)

    @asynccontextmanager
    async def new_client():
        # A new HTTP session each time: cookies must not be shared
        async with aiohttp.ClientSession(trace_configs=[trace_config]) as session:
            yield RecordingClient(
                session,
                username,
                password,
                # No contract: listing contracts after selecting one breaks the
                # session
                contract=None,
                session_auto_refresh=False,
                on_exchange=report.add_exchange,
            )

    def run_keepalive(lifetime: float):
        return probe_keepalive(
            new_client,
            report,
            lifetime,
            args.precision_minutes,
            args.max_wait_minutes,
        )

    async def run() -> None:
        if args.check_auth_validity == "keepalive":
            if not args.lifetime_minutes:
                raise ProbeAbortedError("keepalive needs --lifetime-minutes")
            await run_keepalive(args.lifetime_minutes)
            return

        lifetime = await probe_lifetime(
            new_client, report, args.step_minutes, args.max_wait_minutes
        )
        if args.check_auth_validity == "lifetime":
            return
        if not args.lifetime_minutes and not lifetime.minutes:
            raise ProbeAbortedError(
                "no session lifetime found: keepalive skipped. Rerun it with"
                " --check-auth-validity keepalive --lifetime-minutes"
            )
        if not lifetime.keepalive_detects_death:
            raise ProbeAbortedError(
                "the keepalive does not report a dead session: keepalive skipped,"
                " it needs a different design"
            )
        await run_keepalive(args.lifetime_minutes or lifetime.minutes)

    try:
        await run()
        report.status = "completed"
        return 0

    except ProbeAbortedError as e:
        report.status = f"aborted: {e}"
        print(f"Aborted: {e}", file=sys.stderr)
        return 1

    finally:
        report.save()
        print(f"Report: {report.report_path}")


async def check_spec(
    args: argparse.Namespace,
    username: str,
    password: str,
    trace_config: aiohttp.TraceConfig,
) -> int:
    started = datetime.now()
    directory = args.report_directory or Path(f"spec-report-{started:%Y%m%d-%H%M%S}")

    async with aiohttp.ClientSession(trace_configs=[trace_config]) as session:
        client = CapturingClient(
            session,
            username,
            password,
            # Selected by the probe, after listing the contracts
            contract=None,
            # Exactly one login
            session_auto_refresh=False,
            delay=args.request_delay,
        )
        report = await probe_spec(
            client, contract=args.contract, include_meter=args.include_meter
        )

    text = render_report(report, started=started.isoformat(timespec="seconds"))
    directory.mkdir(parents=True, exist_ok=True)
    report_path = directory / "report.md"
    report_path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Report: {report_path}")

    if report.aborted:
        print(f"Aborted: {report.aborted}", file=sys.stderr)
    return 0 if report.ok else 1


async def amain():
    async def get_requested_data():
        if args.list_contracts:
            contracts = await client.get_contracts()
            contracts = {x["codContrato"]: x for x in contracts}
            return contracts

        if args.contract:
            await client.select_contract(args.contract)

        if args.get_measure:
            return await client.get_measure()

        now_day = datetime.now(LOCAL_TZ).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        seven_days = timedelta(days=7)
        start = args.start
        end = args.end
        if not end:
            if start:
                end = min(now_day, start + seven_days)
            else:
                end = now_day
        if not start:
            start = end - seven_days

        if args.get_historical_consumption:
            return await client.get_historical_consumption(start, end)

        if args.get_historical_generation:
            return await client.get_historical_generation(start, end)

        if args.get_historical_power_demand:
            return await client.get_historical_power_demand()

        if args.get_in_progress_consumption:
            return await client.get_in_progress_consumption()

    logging.basicConfig(
        format="%(asctime)s.%(msecs)03d %(levelname)s %(module)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger = logging.getLogger("ideenergy")
    logger.setLevel(logging.DEBUG)

    parser = build_arg_parser()
    args = parser.parse_args()
    username = args.username or os.environ.get("I_DE_ENERGY_USERNAME", "")
    password = args.password or os.environ.get("I_DE_ENERGY_PASSWORD", "")
    user_token = args.user_token or os.environ.get("I_DE_ENERGY_USER_TOKEN", "")

    if not username or not (password or user_token):
        print("Missing username, or password or user token", file=sys.stderr)
        return 1

    trace_config = aiohttp.TraceConfig()
    # NOTE: --trace-http-requests is a developer-only debugging tool, NOT meant for
    # production. It deliberately dumps everything on the wire, including sensitive
    # data (login payload with plaintext password, session cookies, personal data in
    # responses). Do not "sanitize" it: inspecting the raw traffic is its purpose.
    if args.trace_http_requests:
        trace_config.on_request_start.append(on_request_start)
        trace_config.on_request_end.append(on_request_end)
        trace_config.on_request_chunk_sent.append(on_request_chunk_sent)

    if not (
        args.list_contracts
        or args.get_measure
        or args.get_historical_consumption
        or args.get_historical_generation
        or args.get_historical_power_demand
        or args.get_in_progress_consumption
        or args.check_auth_validity
        or args.check_spec
    ):
        parser.print_help()
        return 1

    if (args.check_spec or args.check_auth_validity) and not password:
        print(
            "--check-spec and --check-auth-validity need the password", file=sys.stderr
        )
        return 1

    if args.check_spec:
        return await check_spec(args, username, password, trace_config)

    if args.check_auth_validity:
        return await check_auth_validity(args, username, password, trace_config)

    async with aiohttp.ClientSession(trace_configs=[trace_config]) as session:
        client = Client(
            username=username,
            password=password or None,
            session=session,
            logger=logger,
            user_token=user_token or None,
        )

        try:
            try:
                data = await get_requested_data()
            except TwoFactorRequiredError as e:
                if not sys.stdin.isatty():
                    print(
                        f"{e}: run it from a terminal to enter the SMS code",
                        file=sys.stderr,
                    )
                    return 1
                if not await complete_two_factor(client, e.challenge):
                    return 1
                data = await get_requested_data()

            if data:
                print(pprint.pformat(data))
                return 0
            else:
                print("Got empty response", file=sys.stderr)
                return 1

        except RequestFailedError as e:
            print(f"Request failed: {e}", file=sys.stderr)
            return 1

        except UserExpiredError as e:
            print(f"User expired, renew auth code via web: {e}", file=sys.stderr)
            return 1

        finally:
            if args.print_user_token:
                print(f"User token: {client.user_token or '(none)'}", file=sys.stderr)


async def on_request_start(
    session: aiohttp.ClientSession,
    trace_config_ctx: SimpleNamespace,
    params: aiohttp.TraceRequestStartParams,
):
    print(f"--> Sending request: {params.method} {params.url}")


async def on_request_end(
    session: aiohttp.ClientSession,
    trace_config_ctx: SimpleNamespace,
    params: aiohttp.TraceRequestStartParams,
):
    print(
        f"<-- Received response: {params.response}"  # ty:ignore[unresolved-attribute]
    )


async def on_request_chunk_sent(
    session: aiohttp.ClientSession,
    context: SimpleNamespace,
    params: aiohttp.TraceRequestStartParams,
):
    raw_data = params.chunk.decode("utf-8")  # ty:ignore[unresolved-attribute]
    print(f"--> Sending chunk: {raw_data}")


def main():
    dotenv.load_dotenv()
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
