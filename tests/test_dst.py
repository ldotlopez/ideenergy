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

"""Regression tests for DST days in historical data (issue #58)."""

import unittest
from datetime import datetime, timedelta

from ideenergy.parsers import (
    parse_historical_consumption,
    parse_historical_generation,
    parse_historical_power_demand_data,
    parse_in_progress_consumption,
)
from ideenergy.tz import LOCAL_TZ as MADRID


def consumption_payload(date: str, hours: int) -> list[dict]:
    return [
        {
            "fechaDesde": date,
            "fechaHasta": date,
            "periodos": ["P1"],
            "total": float(hours),
            "totalesPeriodosTarifarios": [float(hours)],
            "valores": [float(i) for i in range(hours)],
            "valoresPeriodosTarifarios": [[float(i)] for i in range(hours)],
        }
    ]


def generation_payload(date: str, hours: int) -> dict:
    return {
        "fechaPeriodo": f"{date}00:00:00",
        "y": {"data": [[{"valor": str(i)} for i in range(hours)]]},
    }


class DSTTest(unittest.TestCase):
    def assert_contiguous_real_hours(self, periods):
        for p in periods:
            self.assertIsNotNone(p.start.utcoffset())
            self.assertIsNotNone(p.end.utcoffset())
            self.assertIs(p.start.tzinfo, MADRID)
            self.assertIs(p.end.tzinfo, MADRID)
            self.assertEqual(p.end.timestamp() - p.start.timestamp(), 3600)
        for prev, cur in zip(periods, periods[1:]):
            self.assertEqual(prev.end.timestamp(), cur.start.timestamp())

    def test_autumn_consumption_keeps_repeated_hour(self):
        periods = parse_historical_consumption(
            consumption_payload("25-10-2026", 25)
        ).periods

        self.assertEqual(len(periods), 25)
        self.assert_contiguous_real_hours(periods)

        first_two, second_two, three = periods[2], periods[3], periods[4]
        self.assertEqual((first_two.start.hour, first_two.start.fold), (2, 0))
        self.assertEqual((second_two.start.hour, second_two.start.fold), (2, 1))
        self.assertEqual(second_two.value, 3.0)
        self.assertEqual(periods[0].start.utcoffset(), timedelta(hours=2))
        self.assertEqual(first_two.start.utcoffset(), timedelta(hours=2))
        self.assertEqual(second_two.start.utcoffset(), timedelta(hours=1))
        self.assertEqual(three.start, datetime(2026, 10, 25, 3, tzinfo=MADRID))
        self.assertEqual(periods[-1].end, datetime(2026, 10, 26, 0, tzinfo=MADRID))

    def test_spring_consumption_skips_missing_hour(self):
        periods = parse_historical_consumption(
            consumption_payload("29-03-2026", 23)
        ).periods

        self.assertEqual(len(periods), 23)
        self.assert_contiguous_real_hours(periods)

        self.assertEqual(periods[1].start, datetime(2026, 3, 29, 1, tzinfo=MADRID))
        self.assertEqual(periods[1].end, datetime(2026, 3, 29, 3, tzinfo=MADRID))
        self.assertEqual(periods[2].start, datetime(2026, 3, 29, 3, tzinfo=MADRID))
        self.assertEqual(periods[-1].end, datetime(2026, 3, 30, 0, tzinfo=MADRID))

    def test_multi_day_range_does_not_drift_after_dst(self):
        payload = consumption_payload("25-10-2026", 25 + 24)
        periods = parse_historical_consumption(payload).periods

        self.assert_contiguous_real_hours(periods)
        self.assertEqual(periods[25].start, datetime(2026, 10, 26, 0, tzinfo=MADRID))
        self.assertEqual(periods[-1].end, datetime(2026, 10, 27, 0, tzinfo=MADRID))

    def test_regular_day_unchanged(self):
        periods = parse_historical_consumption(
            consumption_payload("20-08-2022", 24)
        ).periods

        start = datetime(2022, 8, 20, tzinfo=MADRID)
        self.assertEqual(
            [(p.start, p.end) for p in periods],
            [
                (start + timedelta(hours=i), start + timedelta(hours=i + 1))
                for i in range(24)
            ],
        )

    def test_autumn_generation_keeps_repeated_hour(self):
        periods = parse_historical_generation(
            generation_payload("25-10-2026", 25)
        ).periods

        self.assertEqual(len(periods), 25)
        self.assert_contiguous_real_hours(periods)
        self.assertEqual((periods[3].start.hour, periods[3].start.fold), (2, 1))
        self.assertEqual(periods[-1].end, datetime(2026, 10, 26, 0, tzinfo=MADRID))

    def test_in_progress_aware_and_repeated_label_gets_fold(self):
        data = {
            "fechas": [
                "2026-10-25 01",
                "2026-10-25 02",
                "2026-10-25 02",
                "2026-10-25 03",
            ],
            "consumos": [1, 2, 3, 4],
        }
        periods = parse_in_progress_consumption(data).periods

        self.assert_contiguous_real_hours(periods)
        self.assertEqual([p.end.fold for p in periods], [0, 0, 1, 0])
        self.assertEqual(periods[1].end.utcoffset(), timedelta(hours=2))
        self.assertEqual(periods[2].end.utcoffset(), timedelta(hours=1))
        self.assertEqual(periods[2].start.utcoffset(), timedelta(hours=2))

    def test_power_demand_is_aware(self):
        payload = {
            "potMaxMens": [
                [{"name": "28/05/2022 22:15", "y": 1.0}],
                [{"name": "28/05/2022 21:15", "y": 2.0}],
            ]
        }
        demands = parse_historical_power_demand_data(payload).demands

        self.assertEqual(
            [d.dt for d in demands],
            [
                datetime(2022, 5, 28, 21, 15, tzinfo=MADRID),
                datetime(2022, 5, 28, 22, 15, tzinfo=MADRID),
            ],
        )
        self.assertEqual(demands[0].dt.utcoffset(), timedelta(hours=2))


if __name__ == "__main__":
    unittest.main()
