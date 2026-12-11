import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from ideenergy.cli import build_arg_parser
from ideenergy.client import _LOGIN_ENDPOINT, CommandError, RequestFailedError
from ideenergy.session_probe import (
    Exchange,
    ProbeAbortedError,
    RecordingClient,
    Report,
    probe_keepalive,
    probe_lifetime,
    redact,
)

ALIVE = {"total": "900", "usSes": "12345678X", "aviso": "15"}
GONE = {"usSes": ""}


class FakeTime:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)
        self.sleeps = []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)


class TestScenarios(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.time = FakeTime()
        self.report = Report(Path(tmp.name), clock=self.time.clock)
        self.clients = []
        self.client = Mock(
            login=AsyncMock(),
            get_historical_consumption=AsyncMock(),
            renew_session=AsyncMock(return_value=ALIVE),
        )

    @asynccontextmanager
    async def new_client(self):
        self.clients.append(self.client)
        yield self.client

    def checks(self):
        lines = self.report.log_path.read_text().splitlines()
        return [x for x in map(json.loads, lines) if x["kind"] == "check"]

    def findings(self):
        return "\n".join(self.report.findings)

    async def test_lifetime_grows_the_waits_with_one_login(self):
        dead = RequestFailedError(Mock(status=403))
        # ok after login, then after 3, 6, 9 and 12 minutes; fails after 15
        self.client.get_contracts = AsyncMock(side_effect=[[]] * 5 + [dead])
        self.client.renew_session.side_effect = [ALIVE, GONE]

        result = await probe_lifetime(
            self.new_client, self.report, 3, 60, self.time.sleep
        )

        self.assertEqual(self.client.login.await_count, 1)
        self.assertEqual(self.time.sleeps, [180, 360, 540, 720, 900])
        self.assertEqual((result.last_ok, result.failed), (12, 15))
        self.assertEqual(result.failed_since_login, 45)
        self.assertTrue(result.keepalive_detects_death)
        self.assertTrue(result.requests_extend)
        self.assertEqual(result.minutes, 12)
        self.assertIn(
            "requests extend the session, which lives 12 to 15", self.findings()
        )
        self.assertIn("reports the dead session", self.findings())

    async def test_lifetime_without_extension(self):
        dead = RequestFailedError(Mock(status=403))
        # ok after 3 and 6 minutes, fails after 9 (18 since login)
        self.client.get_contracts = AsyncMock(side_effect=[[]] * 3 + [dead])
        self.client.renew_session.side_effect = [ALIVE, ALIVE]

        result = await probe_lifetime(
            self.new_client, self.report, 3, 60, self.time.sleep
        )

        self.assertEqual((result.last_ok, result.failed), (6, 9))
        self.assertFalse(result.keepalive_detects_death)
        self.assertIs(result.requests_extend, False)
        self.assertEqual(result.minutes, 9)
        self.assertIn("lives 9 to 18 minutes after login", self.findings())
        self.assertIn("does NOT report", self.findings())

    async def test_lifetime_gives_up_at_the_maximum_wait(self):
        self.client.get_contracts = AsyncMock(return_value=[])

        result = await probe_lifetime(
            self.new_client, self.report, 3, 9, self.time.sleep
        )

        self.assertEqual(self.time.sleeps, [180, 360, 540])
        self.assertIsNone(result.failed)
        self.assertIsNone(result.minutes)

    async def test_lifetime_undecided_without_announcement(self):
        dead = RequestFailedError(Mock(status=403))
        self.client.get_contracts = AsyncMock(side_effect=[[]] * 5 + [dead])
        self.client.renew_session.side_effect = [{"usSes": "1"}, GONE]

        result = await probe_lifetime(
            self.new_client, self.report, 3, 60, self.time.sleep
        )

        self.assertIsNone(result.requests_extend)
        self.assertIsNone(result.minutes)
        self.assertIn("can't tell", self.findings())

    async def test_keepalive_starts_below_the_lifetime(self):
        self.client.get_contracts = AsyncMock(return_value=[])
        self.client.renew_session.side_effect = [ALIVE, ALIVE, ALIVE, GONE]

        await probe_keepalive(
            self.new_client, self.report, 15, 1.5, 60, self.time.sleep
        )

        self.assertEqual(self.client.login.await_count, 1)
        self.assertEqual(self.time.sleeps, [810, 900, 990])
        self.assertIn("extends the session by 15 to 16.5 minutes", self.findings())
        self.assertEqual(self.checks()[-1]["request"], "contracts")

    async def test_keepalive_that_does_not_extend(self):
        self.client.get_contracts = AsyncMock(return_value=[])
        self.client.renew_session.side_effect = [ALIVE, ALIVE, GONE]

        await probe_keepalive(
            self.new_client, self.report, 15, 1.5, 60, self.time.sleep
        )

        self.assertIn("does not extend the session", self.findings())

    async def test_failed_login_aborts_without_retrying(self):
        self.client.login.side_effect = CommandError({"success": "false"})

        with self.assertRaises(ProbeAbortedError):
            await probe_lifetime(self.new_client, self.report, 3, 60, self.time.sleep)

        self.assertEqual(self.client.login.await_count, 1)
        self.assertEqual(self.time.sleeps, [])

    async def test_login_status_is_reported(self):
        async def login():
            self.report.add_exchange(Exchange("POST", "/loginNew/login/", 502, ""))
            raise RequestFailedError(Mock(status=502))

        self.client.login.side_effect = login

        with self.assertRaisesRegex(ProbeAbortedError, "HTTP 502"):
            await probe_lifetime(self.new_client, self.report, 3, 60, self.time.sleep)

        self.assertEqual(self.checks()[0]["request"], "login")
        self.assertEqual(self.checks()[0]["status"], 502)

    async def test_failing_baseline_aborts(self):
        self.client.get_contracts = AsyncMock(side_effect=ValueError)

        with self.assertRaises(ProbeAbortedError):
            await probe_lifetime(self.new_client, self.report, 3, 60, self.time.sleep)

        self.assertEqual(self.time.sleeps, [])
        self.assertIn("error: ValueError", self.report.report_path.read_text())


class TestRecording(unittest.IsolatedAsyncioTestCase):
    async def test_requests_are_recorded_redacted(self):
        response = Mock(status=200)
        response.content.read = AsyncMock(
            return_value=b'{"success": "false", "nombre": "Jane"}'
        )
        failed = Mock(status=403, url=_LOGIN_ENDPOINT, reason="Forbidden")
        failed.read = AsyncMock(return_value=b"<html>user@example.com</html>")
        session = Mock(request=AsyncMock(side_effect=[response, failed]))
        exchanges = []
        client = RecordingClient(
            session, "user@example.com", "hunter2", on_exchange=exchanges.append
        )

        await client.request_bytes("POST", _LOGIN_ENDPOINT)
        with self.assertRaises(RequestFailedError):
            await client.request_bytes("POST", _LOGIN_ENDPOINT)

        self.assertEqual(exchanges[0].url, "/loginNew/login/")
        self.assertEqual(
            exchanges[0].body, {"success": "false", "nombre": "<redacted>"}
        )
        self.assertEqual(exchanges[1].status, 403)
        self.assertEqual(exchanges[1].body, "<html><secret></html>")

    def test_redact_keeps_shape(self):
        body = json.dumps(
            {"usSes": "12345678X", "total": "900", "y": [1, 2, 3, 4], "z": ""}
        ).encode()

        self.assertEqual(
            redact(body),
            {
                "usSes": "<redacted>",
                "total": "900",
                "y": ["<redacted>"] * 3 + ["<1 more>"],
                "z": "",
            },
        )
        self.assertEqual(redact(b'{"usSes": ""}'), {"usSes": ""})
        self.assertEqual(redact(b'{"total": 48867.0}'), {"total": "<redacted>"})


class TestArguments(unittest.TestCase):
    def test_switch(self):
        parse = build_arg_parser().parse_args

        self.assertIsNone(parse([]).check_auth_validity)
        self.assertEqual(parse(["--check-auth-validity"]).check_auth_validity, "all")
        self.assertEqual(
            parse(["--check-auth-validity", "lifetime"]).check_auth_validity,
            "lifetime",
        )
        args = parse([])
        self.assertEqual(
            (args.step_minutes, args.precision_minutes, args.max_wait_minutes),
            (3, 1.5, 60),
        )


if __name__ == "__main__":
    unittest.main()
