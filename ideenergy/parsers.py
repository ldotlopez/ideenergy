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


import itertools
from datetime import UTC, datetime, timedelta
from typing import Any

from . import client
from .types import (
    ConsumptionForPeriod,
    DemandAtInstant,
    HistoricalConsumption,
    HistoricalGeneration,
    HistoricalPowerDemand,
    InProgressConsumption,
    PeriodValue,
)
from .tz import LOCAL_TZ


def _elapsed_hour_period(base_dt: datetime, idx: int) -> tuple[datetime, datetime]:
    """Return the ``idx``-th real elapsed hour from a naive Spanish local origin.

    ``base_dt`` is a naive datetime parsed from upstream, interpreted as
    Europe/Madrid time. Naive ``base_dt + timedelta(hours=idx)`` assumes every
    day has 24 hours, so it invents a 02:00 hour on the spring DST day and
    drops the repeated 02:00 hour on the autumn one, shifting every later
    value. Count hours in UTC and convert each boundary back to Europe/Madrid
    instead. Boundaries are timezone-aware.
    """
    base_utc = base_dt.replace(tzinfo=LOCAL_TZ).astimezone(UTC)
    start = (base_utc + timedelta(hours=idx)).astimezone(LOCAL_TZ)
    end = (base_utc + timedelta(hours=idx + 1)).astimezone(LOCAL_TZ)
    return start, end


def parser_generic_historical_data(data, base_dt: datetime) -> dict[str, Any]:
    def _normalize(idx: int, item: dict | None) -> PeriodValue | None:
        if item is None:
            return None

        start, end = _elapsed_hour_period(base_dt, idx)
        try:
            return PeriodValue(start=start, end=end, value=float(item["valor"]))
        except (KeyError, ValueError, TypeError):
            return None

    g = (_normalize(idx, item) for (idx, item) in enumerate(data["y"]["data"][0]))
    historical_values = [x for x in g if x is not None]
    historical_values = list(
        sorted(historical_values, key=lambda x: x.start.timestamp())
    )

    return {
        # "accumulated": float(data["acumulado"]),
        # "accumulated-co2": float(data["acumuladoCO2"]),
        "historical": historical_values,
    }


def parse_historical_consumption(data) -> HistoricalConsumption:
    def list_to_dict(values, keys):
        return {keys[idx]: values[idx] for idx in range(len(values))}

    start = datetime.strptime(data[0]["fechaDesde"], "%d-%m-%Y").replace(
        hour=0, minute=0, second=0
    )

    period_names = data[0]["periodos"]

    ret = HistoricalConsumption(
        total=data[0]["total"],
        desglosed=list_to_dict(data[0]["totalesPeriodosTarifarios"], period_names),
    )

    for idx, value in enumerate(data[0]["valores"]):
        period_start, period_end = _elapsed_hour_period(start, idx)
        ret.periods.append(
            ConsumptionForPeriod(
                start=period_start,
                end=period_end,
                value=value,
                desglosed=list_to_dict(
                    data[0]["valoresPeriodosTarifarios"][idx], period_names
                ),
            )
        )

    ret.periods = list(sorted(ret.periods, key=lambda x: x.start.timestamp()))

    return ret


def parse_in_progress_consumption(data) -> InProgressConsumption:
    ret = InProgressConsumption()
    periods = ret.periods
    onehour = timedelta(hours=1)
    seen: set[str] = set()
    fechas = data.get("fechas")
    consumos = data.get("consumos")
    if not (fechas and consumos):
        if fechas or consumos:
            raise client.InvalidData(data)
        else:
            # between 00:00 and 01:00: {'mensaje': 'No existen datos disponibles'}
            return ret
    for endstr, value in zip(data["fechas"], data["consumos"]):
        # Labels are period ends in Madrid local time; a repeated label is the
        # second occurrence of the autumn DST hour.
        naive_end = datetime.strptime(endstr, "%Y-%m-%d %H")
        end = naive_end.replace(tzinfo=LOCAL_TZ, fold=1 if endstr in seen else 0)
        seen.add(endstr)
        start = (end.astimezone(UTC) - onehour).astimezone(LOCAL_TZ)
        periods.append(PeriodValue(start=start, end=end, value=value))
    return ret


def parse_historical_generation(data) -> HistoricalGeneration:
    start = datetime.strptime(data["fechaPeriodo"], "%d-%m-%Y%H:%M:%S").replace(
        hour=0, minute=0, second=0
    )

    parsed = parser_generic_historical_data(data, start)

    return HistoricalGeneration(periods=parsed["historical"])


def parse_historical_power_demand_data(data) -> HistoricalPowerDemand:
    def _normalize_item(item: dict) -> DemandAtInstant:
        return DemandAtInstant(
            dt=datetime.strptime(item["name"], "%d/%m/%Y %H:%M").replace(
                tzinfo=LOCAL_TZ, fold=0
            ),
            value=item["y"],
        )

    potMaxMens = data["potMaxMens"]
    potMaxMens = list(itertools.chain.from_iterable(potMaxMens))

    demands = [_normalize_item(x) for x in potMaxMens]
    demands = list(sorted(demands, key=lambda x: x.dt.timestamp()))

    return HistoricalPowerDemand(demands=demands)
