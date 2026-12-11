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

from ideenergy import LOCAL_TZ, Client, MockClient
from ideenergy.cli import parse_local_datetime
from ideenergy.client import (
    _KEEP_SESSION,
    _LOGIN_ENDPOINT,
    InvalidContractError,
    InvalidData,
    RequestFailedError,
)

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
        self.client._last_activity_ts = datetime.now()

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

    async def test_historical_consumption(self):
        with patch(
            "ideenergy.Client.request_bytes",
            new_class=AsyncMock,
            return_value=read_fixture("historical-consumption"),
        ):
            ret = await self.client.get_historical_consumption(self.start, self.end)
            self.assertEqual(ret.total, 48867.0)

    async def test_historical_generation(self):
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

    async def test_historical_power_demand(self):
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
        self.client._last_activity_ts = datetime.now()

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


class TestSession(unittest.IsolatedAsyncioTestCase):
    ICP = {"icp": "trueConectado"}
    ALIVE = {"total": "900", "usSes": "1", "aviso": "15"}
    GONE = {"usSes": ""}

    def make(self, **kwargs):
        client = Client(None, "x", "y", **kwargs)
        client.login = AsyncMock(side_effect=self._login(client))
        client.keepalive = AsyncMock(return_value=self.ALIVE)
        client.request_json = AsyncMock(return_value=self.ICP)
        return client

    @staticmethod
    def _login(client):
        async def login():
            client._last_activity_ts = datetime.now()
            client._session_doubtful = False

        return login

    def expire(self, client):
        client._last_activity_ts = datetime.now() - timedelta(hours=1)

    def fresh(self, client):
        client._last_activity_ts = datetime.now() - timedelta(minutes=5)

    async def test_live_session_does_nothing(self):
        client = self.make()
        self.fresh(client)
        before = client._last_activity_ts

        await client.is_icp_ready()

        client.login.assert_not_awaited()
        client.keepalive.assert_not_awaited()
        self.assertGreater(client._last_activity_ts, before)

    async def test_expired_by_clock_logs_in_once(self):
        client = self.make()
        self.expire(client)

        await client.is_icp_ready()

        client.login.assert_awaited_once()
        client.keepalive.assert_not_awaited()

    async def test_no_activity_logs_in(self):
        client = self.make()

        await client.is_icp_ready()

        client.login.assert_awaited_once()

    async def test_doubtful_uses_keepalive(self):
        client = self.make()
        self.fresh(client)
        client._session_doubtful = True

        await client.is_icp_ready()

        client.keepalive.assert_awaited_once()
        client.login.assert_not_awaited()

    async def test_doubtful_with_empty_usses_logs_in(self):
        client = self.make()
        self.fresh(client)
        client._session_doubtful = True
        client.keepalive.return_value = self.GONE

        await client.is_icp_ready()

        client.keepalive.assert_awaited_once()
        client.login.assert_awaited_once()

    async def test_keepalive_error_propagates_without_login(self):
        client = self.make()
        self.fresh(client)
        client._session_doubtful = True
        client.keepalive.side_effect = RequestFailedError(Mock(status=500))

        with self.assertRaises(RequestFailedError):
            await client.is_icp_ready()

        client.login.assert_not_awaited()

    async def test_client_error_marks_session_doubtful(self):
        client = self.make()
        self.fresh(client)
        client.request_json.side_effect = InvalidData({})

        with self.assertRaises(InvalidData):
            await client.is_icp_ready()

        self.assertTrue(client._session_doubtful)
        self.assertFalse(client.is_logged)

    async def test_other_errors_do_not_mark_doubtful(self):
        client = self.make()
        self.fresh(client)
        client.request_json.side_effect = ValueError()

        with self.assertRaises(ValueError):
            await client.is_icp_ready()

        self.assertFalse(client._session_doubtful)

    async def test_no_auto_refresh_never_refreshes(self):
        client = self.make(session_auto_refresh=False)
        self.expire(client)
        client._session_doubtful = True

        await client.is_icp_ready()

        client.login.assert_not_awaited()
        client.keepalive.assert_not_awaited()

    async def test_concurrent_calls_share_one_login(self):
        client = self.make()
        self.expire(client)

        async def slow_login():
            await asyncio.sleep(0.01)
            await self._login(client)()

        client.login.side_effect = slow_login

        await asyncio.gather(client.is_icp_ready(), client.is_icp_ready())

        client.login.assert_awaited_once()

    async def test_login_with_contract_does_not_deadlock(self):
        client = Client(None, "x", "y", contract="123")
        client.request_bytes = AsyncMock(return_value=b"")

        async def request_json(method, url, **kwargs):
            if url == _LOGIN_ENDPOINT:
                return {"success": "true"}
            return {"success": True}

        client.request_json = AsyncMock(side_effect=request_json)

        await asyncio.wait_for(client.is_icp_ready(), timeout=2)

        self.assertTrue(client.is_logged)
        self.assertEqual(client.contract, "123")

    async def test_renew_session_alive_only_keepalive(self):
        client = self.make()
        self.fresh(client)

        self.assertIsNone(await client.renew_session())

        client.keepalive.assert_awaited_once()
        client.login.assert_not_awaited()

    async def test_renew_session_expired_logs_in(self):
        client = self.make()
        self.expire(client)

        await client.renew_session()

        client.login.assert_awaited_once()
        client.keepalive.assert_not_awaited()

    async def test_renew_session_empty_usses_logs_in(self):
        client = self.make()
        self.fresh(client)
        client.keepalive.return_value = self.GONE

        await client.renew_session()

        client.login.assert_awaited_once()

    async def test_keepalive_updates_clock(self):
        client = Client(None, "x", "y")
        client.request_json = AsyncMock(return_value=self.ALIVE)
        client._session_doubtful = True

        self.assertEqual(await client.keepalive(), self.ALIVE)

        self.assertTrue(client.is_logged)

    async def test_keepalive_empty_usses_clears_clock(self):
        client = Client(None, "x", "y")
        self.fresh(client)
        client.request_json = AsyncMock(return_value=self.GONE)

        self.assertEqual(await client.keepalive(), self.GONE)

        self.assertIsNone(client._last_activity_ts)
        self.assertFalse(client.is_logged)

    async def test_success_clears_doubtful_without_auto_refresh(self):
        client = self.make(session_auto_refresh=False)
        self.fresh(client)
        client.request_json.side_effect = InvalidData({})
        with self.assertRaises(InvalidData):
            await client.is_icp_ready()
        self.assertTrue(client._session_doubtful)

        client.request_json.side_effect = None
        client.request_json.return_value = self.ICP
        await client.is_icp_ready()

        self.assertTrue(client.is_logged)

    async def test_real_keepalive_sent_once_for_doubtful_session(self):
        client = Client(None, "x", "y")
        client.login = AsyncMock()
        client.request_json = AsyncMock(
            side_effect=lambda method, url, **kw: (
                self.ALIVE if url == _KEEP_SESSION else self.ICP
            )
        )
        self.fresh(client)
        client._session_doubtful = True

        await client.is_icp_ready()
        await client.is_icp_ready()

        urls = [c.args[1] for c in client.request_json.await_args_list]
        self.assertEqual(urls.count(_KEEP_SESSION), 1)
        client.login.assert_not_awaited()

    async def test_renew_session_error_propagates_without_login(self):
        client = self.make()
        self.fresh(client)
        client.keepalive.side_effect = RequestFailedError(Mock(status=500))

        with self.assertRaises(RequestFailedError):
            await client.renew_session()

        client.login.assert_not_awaited()

    async def test_renew_session_without_auto_refresh(self):
        client = self.make(session_auto_refresh=False)
        self.fresh(client)
        await client.renew_session()
        client.keepalive.assert_awaited_once()
        client.login.assert_not_awaited()

        self.expire(client)
        await client.renew_session()
        client.login.assert_awaited_once()

        self.fresh(client)
        client.keepalive.return_value = self.GONE
        await client.renew_session()
        self.assertEqual(client.login.await_count, 2)

    async def test_nested_auth_required_logs_in_once(self):
        client = self.make()
        self.expire(client)
        client.request_json = AsyncMock(
            side_effect=[
                json.loads(read_fixture("historical-power-demand-limits")),
                json.loads(read_fixture("historical-power-demand")),
            ]
        )

        await asyncio.wait_for(client.get_historical_power_demand(), timeout=2)

        client.login.assert_awaited_once()


class TestCliHelpers(unittest.TestCase):
    def test_parse_local_datetime_attaches_madrid_to_naive(self):
        dt = parse_local_datetime("2026-07-01T10:00")
        self.assertIs(dt.tzinfo, LOCAL_TZ)
        self.assertEqual(dt.utcoffset(), timedelta(hours=2))

    def test_parse_local_datetime_keeps_explicit_offset(self):
        dt = parse_local_datetime("2026-07-01T10:00:00+00:00")
        self.assertEqual(dt.utcoffset(), timedelta(0))


class TestMockClient(unittest.IsolatedAsyncioTestCase):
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


class TestKeepaliveResponse(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Client(None, "x", "y")
        self.client.request_json = AsyncMock()

    async def keepalive(self, response, warns=True):
        self.client.request_json.return_value = response
        if not warns:
            with self.assertNoLogs("ideenergy.client", "WARNING"):
                await self.client.keepalive()
            return None

        with self.assertLogs("ideenergy.client", "WARNING") as logs:
            await self.client.keepalive()
        return logs

    async def test_expected_responses_do_not_warn(self):
        await self.keepalive({"usSes": "1", "total": "900", "aviso": "15"}, False)
        await self.keepalive({"usSes": ""}, False)
        # New fields are harmless
        await self.keepalive({"usSes": "1", "new": 1}, False)

    async def test_wrong_type_warns_and_does_not_count_as_alive(self):
        logs = await self.keepalive({"usSes": 12345678})

        self.assertIn("usSes", logs.output[0])
        self.assertIn("/issues", logs.output[0])
        self.assertNotIn("12345678", logs.output[0])
        self.assertIsNone(self.client._last_activity_ts)

    async def test_announced_lifetime_equal_to_default_does_not_warn(self):
        await self.keepalive({"usSes": "1", "total": "900"}, False)

    async def test_announced_lifetime_different_from_default_warns(self):
        logs = await self.keepalive({"usSes": "1", "total": "600"})

        self.assertIn("600 s", logs.output[0])
        self.assertIn("900 s", logs.output[0])
        self.assertIn("/issues", logs.output[0])

    async def test_dead_session_does_not_warn_about_lifetime(self):
        await self.keepalive({"usSes": "", "total": "0"}, False)

    async def test_custom_client_timeout_does_not_change_comparison(self):
        self.client = Client(None, "x", "y", session_timeout=600)
        self.client.request_json = AsyncMock()
        await self.keepalive({"usSes": "1", "total": "900"}, False)

    async def test_non_numeric_or_missing_total_does_not_warn(self):
        await self.keepalive({"usSes": "1", "total": "abc"}, False)
        await self.keepalive({"usSes": "1"}, False)

    async def test_missing_field_warns(self):
        logs = await self.keepalive({"total": "900"})

        self.assertIn("usSes", logs.output[0])

    async def test_unexpected_body_warns(self):
        await self.keepalive(["not", "an", "object"])


class TestContractSelection(unittest.IsolatedAsyncioTestCase):
    LIST = {"success": True, "contratos": [{"codContrato": "1"}]}
    SELECTED = {"success": True}

    def client(self, contract):
        client = Client(None, "x", "y", contract=contract, session_auto_refresh=False)
        client.request_json = AsyncMock(side_effect=[self.LIST, self.SELECTED])
        return client

    async def test_listing_restores_the_selection(self):
        client = self.client("123")

        self.assertEqual(await client.get_contracts(), self.LIST["contratos"])

        urls = [x.args[1] for x in client.request_json.await_args_list]
        self.assertTrue(urls[0].endswith("/cto/listaCtos/"))
        self.assertTrue(urls[1].endswith("/cto/seleccion/123"))

    async def test_nothing_to_restore_without_contract(self):
        client = self.client(None)

        await client.get_contracts()

        self.assertEqual(client.request_json.await_count, 1)

    async def test_failed_restore_raises(self):
        client = self.client("123")
        client.request_json.side_effect = [self.LIST, {"success": False}]

        with self.assertRaises(InvalidContractError):
            await client.get_contracts()


if __name__ == "__main__":
    unittest.main()
