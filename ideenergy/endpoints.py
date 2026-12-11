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


_BASE_URL = "https://www.i-de.es"
_REST_BASE_URL = f"{_BASE_URL}/consumidores/rest"

# Expected requests and responses: see spec.py and docs/api.md

# Session
_LOGIN_ENDPOINT = f"{_REST_BASE_URL}/loginNew/login/"
_KEEP_SESSION = f"{_REST_BASE_URL}/loginNew/mantenerSesion/"

# Two-factor (SMS) authentication: checks the code. See docs/2fa-flow.md
_TWO_FACTOR_CHECK_ENDPOINT = f"{_REST_BASE_URL}/usuarioNew/activarUsuarioCaducado/"

# Contracts
_CONTRACTS_ENDPOINT = f"{_REST_BASE_URL}/cto/listaCtos/"
_CONTRACT_SELECTION_ENDPOINT = f"{_REST_BASE_URL}/cto/seleccion/"
_CONTRACT_DETAILS_ENDPOINT = f"{_REST_BASE_URL}/detalleCto/detalle/"

# Meter: slow, and can get the account blocked. Not known whether ICP status
# contacts the meter
_MEASURE_ENDPOINT = f"{_REST_BASE_URL}/escenarioNew/obtenerMedicionOnline/24"
_ICP_STATUS_ENDPOINT = f"{_REST_BASE_URL}/rearmeICP/consultarEstado"

# Consumption and generation
_CONSUMPTION_PERIOD_ENDPOINT = (
    f"{_REST_BASE_URL}/consumoNew/obtenerDatosConsumoDH/"
    "{start:%d-%m-%Y}/"
    "{end:%d-%m-%Y}/"
    "horas/USU/"
)
_CONSUMPTION_IN_PROGRESS_ENDPOINT = (
    f"{_REST_BASE_URL}/consumoNew/obtenerConsumoEnCurso/"
)
_GENERATION_PERIOD_ENDPOINT = (
    f"{_REST_BASE_URL}/consumoNew/obtenerDatosGeneracionPeriodo/"
    "fechaInicio/{start:%d-%m-%Y}00:00:00/"
    "fechaFinal/{end:%d-%m-%Y}00:00:00/"
)

# Power demand
_POWER_DEMAND_LIMITS_ENDPOINT = (
    f"{_REST_BASE_URL}/consumoNew/obtenerLimitesFechasPotencia/"
)
_POWER_DEMAND_PERIOD_ENDPOINT = (
    f"{_REST_BASE_URL}/consumoNew/obtenerPotenciasMaximasRangoV2/"
    # fecMin and fecMax are provided by _POWER_DEMAND_LIMITS_ENDPOINT
    "{fecMin}/{fecMax}"
)
