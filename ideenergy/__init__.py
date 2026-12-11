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


from .client import (
    Client,
    ClientError,
    CommandError,
    InvalidContractError,
    InvalidData,
    InvalidTwoFactorCodeError,
    RequestFailedError,
    TwoFactorChallenge,
    TwoFactorRequiredError,
    UserExpiredError,
)
from .mock import MockClient
from .types import (
    ConsumptionForPeriod,
    DemandAtInstant,
    HistoricalConsumption,
    HistoricalGeneration,
    HistoricalPowerDemand,
    Measure,
    PeriodValue,
)
from .tz import LOCAL_TZ

# def sanitize_address(address):
#     return " ".join([x.strip().capitalize() for x in address.split(" ") if x])


__all__ = [
    "LOCAL_TZ",
    "Client",
    "ClientError",
    "CommandError",
    "ConsumptionForPeriod",
    "DemandAtInstant",
    "HistoricalConsumption",
    "HistoricalGeneration",
    "HistoricalPowerDemand",
    "InvalidContractError",
    "InvalidData",
    "InvalidTwoFactorCodeError",
    "Measure",
    "MockClient",
    "PeriodValue",
    "RequestFailedError",
    "TwoFactorChallenge",
    "TwoFactorRequiredError",
    "UserExpiredError",
]
