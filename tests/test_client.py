#!/usr/bin/env python3

# Copyright (C) 2021-2022 Luis López <luis@cuarentaydos.com>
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


import asyncio
import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import aiohttp

from ideenergy import (
    LOCAL_TZ,
    Client,
    CommandError,
    ICPReconnectResult,
    InvalidData,
    MockClient,
)
from ideenergy.cli import parse_local_datetime, probe_auth_validity
from ideenergy.endpoints import _ICP_RECONNECT_ENDPOINT, _LOGIN_ENDPOINT

FIXTURES_DIR = os.path.dirname(__file__) + "/fixtures"


def read_fixture(fixture_name: str):
    with open(f"{FIXTURES_DIR}/{fixture_name}.bin", "rb") as fh:
        return fh.read()


class TestClient(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Client(None, "x", "y")
        self.end = datetime.now(LOCAL_TZ).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        self.start = self.end - timedelta(days=7)

    async def test_login_ok(self):
        with patch(
            "ideenergy.Client.request_bytes",
            new_class=AsyncMock,
            return_value=read_fixture("login-ok"),
        ) as fn:
            await self.client.login()

        self.assertEqual(fn.await_count, 2)
        self.assertEqual(fn.await_args_list[0].args, ("GET", "https://www.i-de.es"))
        self.assertEqual(fn.await_args_list[1].args, ("POST", _LOGIN_ENDPOINT))

    @patch("ideenergy.Client.is_logged", return_value=True)
    async def test_historical_consumption(self, _):
        with patch(
            "ideenergy.Client.request_bytes",
            new_class=AsyncMock,
            return_value=read_fixture("historical-consumption"),
        ):
            ret = await self.client.get_historical_consumption(self.start, self.end)
            self.assertEqual(ret.total, 48867.0)

    @patch("ideenergy.Client.is_logged", return_value=True)
    async def test_historical_generation(self, _):
        with patch(
            "ideenergy.Client.request_bytes",
            new_class=AsyncMock,
            side_effect=[read_fixture("historical-generation")],
        ):
            # The fixture covers 2022-08-19 .. 2022-08-25; periods are trimmed
            # to the requested range, so ask for exactly that week.
            start = datetime(2022, 8, 19, tzinfo=LOCAL_TZ)
            ret = await self.client.get_historical_generation(
                start, start + timedelta(days=7)
            )

            self.assertEqual(len(ret.periods), 168)
            self.assertEqual(
                ret.periods[25].start, datetime(2022, 8, 20, 1, 0, tzinfo=LOCAL_TZ)
            )
            self.assertEqual(ret.periods[25].value, 0.0)

    @patch("ideenergy.Client.is_logged", return_value=True)
    async def test_historical_power_demand(self, _):
        with patch(
            "ideenergy.Client.request_bytes",
            new_class=AsyncMock,
            side_effect=[
                read_fixture("historical-power-demand-limits"),
                read_fixture("historical-power-demand"),
            ],
        ):
            ret = await self.client.get_historical_power_demand()

            self.assertEqual(len(ret.demands), 58)
            self.assertEqual(
                ret.demands[25].dt, datetime(2022, 5, 28, 22, 15, tzinfo=LOCAL_TZ)
            )
            self.assertEqual(ret.demands[25].value, 2816.0)


class TestICPReconnect(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Client(None, "x", "y")
        logged_in = patch.object(Client, "is_logged", True)
        logged_in.start()
        self.addCleanup(logged_in.stop)

    async def test_reconnect_returns_typed_result(self):
        for success, max_reached, rearme, expected in (
            ("true", "false", 0, ICPReconnectResult(True, False, 0)),
            (True, True, "2", ICPReconnectResult(True, True, 2)),
        ):
            data = {"success": success, "maximoRearme": max_reached, "rearme": rearme}
            with (
                self.subTest(data=data),
                patch.object(Client, "request_json", return_value=data) as request,
            ):
                self.assertEqual(await self.client.reconnect_icp(), expected)
                request.assert_awaited_once_with(
                    "POST", _ICP_RECONNECT_ENDPOINT, json={}
                )

    async def test_reconnect_rejection_raises_command_error(self):
        for data in ({}, {"success": False}, {"success": "false"}):
            with (
                self.subTest(data=data),
                patch.object(Client, "request_json", return_value=data),
                self.assertRaises(CommandError) as error,
            ):
                await self.client.reconnect_icp()
            self.assertEqual(error.exception.data, data)

    async def test_reconnect_invalid_response_raises_invalid_data(self):
        for data in (
            [],
            {"success": True, "rearme": 0},
            {"success": True, "maximoRearme": False},
            {"success": True, "maximoRearme": False, "rearme": "unknown"},
        ):
            with (
                self.subTest(data=data),
                patch.object(Client, "request_json", return_value=data),
                self.assertRaises(InvalidData),
            ):
                await self.client.reconnect_icp()

    async def test_reconnect_invalid_json_raises_invalid_data(self):
        with (
            patch.object(
                Client, "request_json", side_effect=ValueError("invalid json")
            ),
            self.assertRaises(InvalidData),
        ):
            await self.client.reconnect_icp()


def historical_payload(date: str, hours: int) -> bytes:
    return json.dumps(
        [
            {
                "fechaDesde": date,
                "periodos": ["P1"],
                "total": float(hours),
                "totalesPeriodosTarifarios": [float(hours)],
                "valores": [float(i) for i in range(hours)],
                "valoresPeriodosTarifarios": [[float(i)] for i in range(hours)],
            }
        ]
    ).encode("iso-8859-1")


class TestAwareRange(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Client(None, "x", "y")
        patcher = patch("ideenergy.Client.is_logged", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_naive_range_rejected_without_requests(self):
        naive = datetime(2026, 1, 1)
        aware = datetime(2026, 1, 2, tzinfo=LOCAL_TZ)
        for method in ("get_historical_consumption", "get_historical_generation"):
            fn = getattr(self.client, method)
            with patch("ideenergy.Client.request_bytes", new_callable=AsyncMock) as rb:
                with self.assertRaisesRegex(ValueError, "start must be"):
                    await fn(naive, aware)
                with self.assertRaisesRegex(ValueError, "end must be"):
                    await fn(aware, naive)
                with self.assertRaisesRegex(ValueError, "end must be"):
                    await fn(aware - timedelta(days=1), naive)
                rb.assert_not_awaited()

    async def test_naive_end_alone_names_end(self):
        naive = datetime(2026, 1, 1)
        with patch("ideenergy.Client.request_bytes", new_callable=AsyncMock) as rb:
            with self.assertRaisesRegex(ValueError, "end must be"):
                await self.client.get_historical_consumption(end=naive)
            rb.assert_not_awaited()

    async def test_utc_input_uses_madrid_date_in_url(self):
        # 23:30 UTC on Jan 1st is already 00:30 on Jan 2nd in Madrid
        start = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)
        end = start + timedelta(days=1)
        for method in ("get_historical_consumption", "get_historical_generation"):
            with patch(
                "ideenergy.Client.request_json",
                new_callable=AsyncMock,
                side_effect=KeyError,
            ) as rj:
                with self.assertRaises(KeyError):
                    await getattr(self.client, method)(start, end)
            url = rj.await_args.args[1]
            self.assertIn("02-01-2026", url)
            self.assertIn("03-01-2026", url)
            self.assertNotIn("01-01-2026", url)

    async def test_trim_by_instant_on_repeated_hour(self):
        payload = historical_payload("25-10-2026", 25)
        # Window covers the second 02:00 hour (01:00 UTC) up to 04:00 local.
        start = datetime(2026, 10, 25, 1, 0, tzinfo=UTC)  # 02:00 fold=1
        end = datetime(2026, 10, 25, 4, 0, tzinfo=LOCAL_TZ)  # 03:00 UTC
        with patch(
            "ideenergy.Client.request_bytes",
            new_callable=AsyncMock,
            return_value=payload,
        ):
            ret = await self.client.get_historical_consumption(start, end)

        self.assertEqual([p.value for p in ret.periods], [3.0, 4.0])
        self.assertEqual(ret.periods[0].start.fold, 1)
        self.assertEqual(ret.periods[0].start.timestamp(), start.timestamp())

    async def test_reversed_range_is_sorted(self):
        payload = historical_payload("20-08-2022", 24)
        start = datetime(2022, 8, 20, tzinfo=LOCAL_TZ)
        with patch(
            "ideenergy.Client.request_bytes",
            new_callable=AsyncMock,
            return_value=payload,
        ):
            ret = await self.client.get_historical_consumption(
                start + timedelta(hours=3), start
            )
        self.assertEqual(len(ret.periods), 3)


class TestCliHelpers(unittest.TestCase):
    def test_parse_local_datetime_attaches_madrid_to_naive(self):
        dt = parse_local_datetime("2026-07-01T10:00")
        self.assertIs(dt.tzinfo, LOCAL_TZ)
        self.assertEqual(dt.utcoffset(), timedelta(hours=2))

    def test_parse_local_datetime_keeps_explicit_offset(self):
        dt = parse_local_datetime("2026-07-01T10:00:00+00:00")
        self.assertEqual(dt.utcoffset(), timedelta(0))


class TestMockClient(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_icp(self):
        client = MockClient(None, "x", "y")

        self.assertEqual(
            await client.reconnect_icp(), ICPReconnectResult(True, False, 0)
        )

    async def test_login_sets_contract_and_session(self):
        client = MockClient(None, "x", "y", contract="123456789")

        await client.login()

        self.assertTrue(client.is_logged)
        self.assertEqual(client.contract, "123456789")

    async def test_historical_consumption_is_deterministic(self):
        client = MockClient(None, "x", "y")
        start = datetime(2026, 1, 1, tzinfo=LOCAL_TZ)
        end = start + timedelta(days=1)

        ret = await client.get_historical_consumption(start, end)

        self.assertEqual(len(ret.periods), 24)
        self.assertEqual(ret.periods[0].start, start)
        self.assertEqual(ret.periods[-1].end, end)
        self.assertEqual(ret.total, sum(period.value for period in ret.periods))

    async def test_naive_range_rejected(self):
        client = MockClient(None, "x", "y")
        naive = datetime(2026, 1, 1)
        aware = datetime(2026, 1, 2, tzinfo=LOCAL_TZ)

        with self.assertRaisesRegex(ValueError, "start must be timezone-aware"):
            await client.get_historical_consumption(naive, aware)
        with self.assertRaisesRegex(ValueError, "end must be timezone-aware"):
            await client.get_historical_consumption(aware, naive)

    async def test_defaults_to_last_seven_days(self):
        client = MockClient(None, "x", "y")

        ret = await client.get_historical_consumption()

        self.assertIn(len(ret.periods), (167, 168, 169))

    async def test_autumn_dst_day_has_25_contiguous_hours(self):
        client = MockClient(None, "x", "y")
        start = datetime(2026, 10, 25, tzinfo=LOCAL_TZ)
        end = datetime(2026, 10, 26, tzinfo=LOCAL_TZ)

        periods = (await client.get_historical_consumption(start, end)).periods

        self.assertEqual(len(periods), 25)
        for p in periods:
            self.assertIs(p.start.tzinfo, LOCAL_TZ)
            self.assertEqual(p.end.timestamp() - p.start.timestamp(), 3600)
        for prev, cur in zip(periods, periods[1:]):
            self.assertEqual(prev.end.timestamp(), cur.start.timestamp())
        self.assertEqual(periods[0].start, start)
        self.assertEqual(periods[-1].end, end)

    async def test_concurrent_clients_do_not_share_state(self):
        client1 = MockClient(None, "x", "y", contract="111")
        client2 = MockClient(None, "x", "y", contract="222")

        await asyncio.gather(client1.login(), client2.login())
        details1, details2 = await asyncio.gather(
            client1.get_contract_details(), client2.get_contract_details()
        )

        self.assertEqual(client1.contract, "111")
        self.assertEqual(client2.contract, "222")
        self.assertEqual(details1["codContrato"], 123456789.0)
        self.assertEqual(details2["codContrato"], 123456789.0)


class TestAuthValidityProbe(unittest.IsolatedAsyncioTestCase):
    async def test_probe_stops_on_failure(self):
        class FakeClient:
            def __init__(self):
                self.login_calls = 0
                self.check_calls = 0

            async def login(self):
                self.login_calls += 1

            async def get_historical_consumption(self):
                self.check_calls += 1
                if self.check_calls == 3:
                    raise RuntimeError("auth expired")

            def __str__(self):
                return "fake-client"

        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        client = FakeClient()
        logger = Mock()

        ret = await probe_auth_validity(client, logger, sleep=fake_sleep)

        self.assertEqual(ret, 1)
        self.assertEqual(client.login_calls, 1)
        self.assertEqual(client.check_calls, 3)
        self.assertEqual(sleeps, [0, 300, 600])


if __name__ == "__main__":
    unittest.main()
