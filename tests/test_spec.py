import json
import os
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, Mock

from ideenergy import LOCAL_TZ, endpoints
from ideenergy.cli import build_arg_parser
from ideenergy.spec import NULL, Finding, ListOf, Obj, find_spec, validate
from ideenergy.spec_probe import (
    CapturingClient,
    Exchange,
    probe_spec,
    render_report,
)

FIXTURES_DIR = os.path.dirname(__file__) + "/fixtures"
NOW = datetime(2026, 1, 1, tzinfo=LOCAL_TZ)


def read_fixture(name):
    with open(f"{FIXTURES_DIR}/{name}.bin", encoding="iso-8859-1") as fh:
        return json.load(fh)


class TestValidate(unittest.TestCase):
    SHAPE = Obj(
        {"a": str, "b": ListOf(Obj({"c": (int, NULL)})), "d": bool},
        optional=frozenset({"d"}),
        ignored=frozenset({"x"}),
    )

    def test_matching_value(self):
        value = {"a": "1", "b": [{"c": 1}, {"c": None}], "x": 0}
        self.assertEqual(validate(value, self.SHAPE), [])

    def test_differences(self):
        value = {"b": [{"c": "1"}, {"c": "2"}], "d": 1, "new": "secret"}
        self.assertEqual(
            validate(value, self.SHAPE),
            [
                Finding("$.a", "missing"),
                Finding("$.b[].c", "type", "int | null, got str"),
                Finding("$.d", "type", "bool, got int"),
                Finding("$.new", "unknown"),
            ],
        )

    def test_bool_is_not_a_number(self):
        self.assertEqual(
            validate(True, (int, float)),
            [Finding("$", "type", "int | float, got bool")],
        )

    def test_findings_hold_no_values(self):
        findings = validate({"a": "secret-value", "b": "secret-value"}, self.SHAPE)
        self.assertNotIn("secret", repr(findings))

    def test_unknown_keys_that_look_like_data_are_masked(self):
        [finding] = validate({"a": "", "b": [], "12345678": 1}, self.SHAPE)
        self.assertEqual(finding.path, "$.<number>")


class TestSpecs(unittest.TestCase):
    def test_recorded_responses_match_the_spec(self):
        cases = [
            ("login-ok", "POST", endpoints._LOGIN_ENDPOINT),
            (
                "historical-consumption",
                "GET",
                endpoints._CONSUMPTION_PERIOD_ENDPOINT.format(start=NOW, end=NOW),
            ),
            (
                "historical-generation",
                "GET",
                endpoints._GENERATION_PERIOD_ENDPOINT.format(start=NOW, end=NOW),
            ),
            (
                "historical-power-demand",
                "GET",
                endpoints._POWER_DEMAND_PERIOD_ENDPOINT.format(
                    fecMin="01-03-202100:00:00", fecMax="30-11-202523:00:00"
                ),
            ),
            (
                "historical-power-demand-limits",
                "GET",
                endpoints._POWER_DEMAND_LIMITS_ENDPOINT,
            ),
        ]
        for fixture, method, url in cases:
            with self.subTest(fixture):
                spec = find_spec(method, url)
                self.assertIsNotNone(spec)
                self.assertEqual(validate(read_fixture(fixture), spec.response), [])

    def test_urls_match_their_spec(self):
        cases = [
            ("POST", endpoints._KEEP_SESSION, "keepalive"),
            ("GET", endpoints._CONTRACTS_ENDPOINT, "contracts"),
            (
                "GET",
                endpoints._CONTRACT_SELECTION_ENDPOINT + "123",
                "contract selection",
            ),
            ("GET", endpoints._MEASURE_ENDPOINT, "meter reading"),
            ("POST", endpoints._ICP_STATUS_ENDPOINT, "ICP status"),
        ]
        for method, url, name in cases:
            with self.subTest(name):
                self.assertEqual(find_spec(method, url).name, name)

    def test_method_must_match(self):
        self.assertIsNone(find_spec("GET", endpoints._LOGIN_ENDPOINT))


CONTRACTS = {
    "success": True,
    "contratos": [{"codContrato": "1", "cups": "X", "direccion": "Y"}],
}


class FakeClient:
    """Answers like the real client and records what it would have requested."""

    def __init__(self):
        self.exchanges = []
        answer = self.answer
        e = endpoints
        self.login = answer("POST", e._LOGIN_ENDPOINT, {"success": "true"})
        self.renew_session = answer(
            "POST", e._KEEP_SESSION, {"usSes": "1", "total": "900"}
        )
        self.get_contracts = AsyncMock(side_effect=self._contracts)
        self.select_contract = answer(
            "GET", e._CONTRACT_SELECTION_ENDPOINT + "1", {"success": True}
        )
        self.get_contract_details = answer(
            "GET",
            e._CONTRACT_DETAILS_ENDPOINT,
            {"codContrato": 1.0, "cups": "X", "listContador": [{"tipMarca": "Z"}]},
        )
        self.get_historical_consumption = answer(
            "GET",
            e._CONSUMPTION_PERIOD_ENDPOINT.format(start=NOW, end=NOW),
            read_fixture("historical-consumption"),
        )
        self.get_historical_generation = answer(
            "GET", e._GENERATION_PERIOD_ENDPOINT.format(start=NOW, end=NOW), status=403
        )
        self.get_historical_power_demand = answer(
            "GET",
            e._POWER_DEMAND_LIMITS_ENDPOINT,
            read_fixture("historical-power-demand-limits"),
        )
        self.get_measure = Mock()
        self.is_icp_ready = Mock()
        self.get_in_progress_consumption = Mock()

    def answer(self, method, url, data=None, status=200):
        async def fn(*args, **kwargs):
            self.exchanges.append(Exchange(method, url, status, data))
            if status != 200:
                raise RuntimeError("request failed")
            return data

        return AsyncMock(side_effect=fn)

    async def _contracts(self):
        self.exchanges.append(
            Exchange("GET", endpoints._CONTRACTS_ENDPOINT, 200, CONTRACTS)
        )
        return CONTRACTS["contratos"]


class TestProbe(unittest.IsolatedAsyncioTestCase):
    async def test_live_api_matching_the_spec(self):
        client = FakeClient()

        report = await probe_spec(client)

        self.assertTrue(report.ok, render_report(report, started="now"))
        client.select_contract.assert_awaited_once_with("1")
        self.assertIn(
            "expected: accounts without generation",
            render_report(report, started="now"),
        )

    async def test_meter_is_not_contacted_by_default(self):
        client = FakeClient()

        report = await probe_spec(client)

        client.get_measure.assert_not_called()
        client.is_icp_ready.assert_not_called()
        client.get_in_progress_consumption.assert_not_called()
        self.assertIn(
            "- meter reading (contacts the meter)", render_report(report, started="now")
        )

    async def test_contract_is_selected_after_listing_the_contracts(self):
        client = FakeClient()

        await probe_spec(client, contract="7")

        client.select_contract.assert_awaited_once_with("7")
        calls = [x.url for x in client.exchanges]
        self.assertLess(
            calls.index(endpoints._CONTRACTS_ENDPOINT),
            calls.index(endpoints._CONTRACT_SELECTION_ENDPOINT + "1"),
        )

    async def test_differences_are_reported_without_values(self):
        client = FakeClient()
        client.renew_session = client.answer(
            "POST", endpoints._KEEP_SESSION, {"usSes": 1, "new": "secret"}
        )

        report = await probe_spec(client)

        text = render_report(report, started="now")
        self.assertFalse(report.ok)
        self.assertIn("`$.usSes`: type (str, got int)", text)
        self.assertIn("`$.new`: unknown", text)
        self.assertNotIn("secret", text)

    async def test_unexpected_status_fails(self):
        client = FakeClient()
        client.get_contract_details = client.answer(
            "GET", endpoints._CONTRACT_DETAILS_ENDPOINT, status=500
        )

        report = await probe_spec(client)

        self.assertFalse(report.ok)
        self.assertIn("unexpected HTTP status", render_report(report, started="now"))

    async def test_failed_login_stops_without_retrying(self):
        client = FakeClient()
        client.login = client.answer("POST", endpoints._LOGIN_ENDPOINT, status=503)

        report = await probe_spec(client)

        client.login.assert_awaited_once()
        client.get_contracts.assert_not_awaited()
        self.assertIn("HTTP 503", report.aborted)
        self.assertFalse(report.ok)


class TestCapturingClient(unittest.IsolatedAsyncioTestCase):
    async def test_waits_before_each_request_but_the_login(self):
        sleep = AsyncMock()
        client = CapturingClient(Mock(), "user", "secret", delay=15, sleep=sleep)
        client.request_bytes = AsyncMock(return_value=b'{"success": "true"}')

        await client.request_json("POST", endpoints._LOGIN_ENDPOINT)
        sleep.assert_not_awaited()

        await client.request_json("GET", endpoints._CONTRACTS_ENDPOINT)
        sleep.assert_awaited_once_with(15)
        self.assertEqual([x.status for x in client.exchanges], [200, 200])


class TestCommandLine(unittest.TestCase):
    def test_options(self):
        args = build_arg_parser().parse_args(["--check-spec", "--include-meter"])
        self.assertTrue(args.check_spec)
        self.assertTrue(args.include_meter)
        self.assertEqual(args.request_delay, 15)
