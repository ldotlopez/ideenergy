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

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, TypeVar

import aiohttp

from . import parsers, spec
from .endpoints import (
    _BASE_URL,
    _CONSUMPTION_IN_PROGRESS_ENDPOINT,
    _CONSUMPTION_PERIOD_ENDPOINT,
    _CONTRACT_DETAILS_ENDPOINT,
    _CONTRACT_SELECTION_ENDPOINT,
    _CONTRACTS_ENDPOINT,
    _GENERATION_PERIOD_ENDPOINT,
    _ICP_STATUS_ENDPOINT,
    _KEEP_SESSION,
    _LOGIN_ENDPOINT,
    _MEASURE_ENDPOINT,
    _POWER_DEMAND_LIMITS_ENDPOINT,
    _POWER_DEMAND_PERIOD_ENDPOINT,
    _REST_BASE_URL,
    _TWO_FACTOR_CHECK_ENDPOINT,
)
from .types import (
    HistoricalConsumption,
    HistoricalGeneration,
    HistoricalPowerDemand,
    InProgressConsumption,
    Measure,
    PeriodValue,
)
from .tz import LOCAL_TZ, as_local

LOGGER = logging.getLogger(__name__)

I_DE_ENERGY_DUMP_DIRECTORY = os.environ.get("I_DE_ENERGY_DUMP_DIRECTORY", "")
I_DE_ENERGY_DUMP = bool(I_DE_ENERGY_DUMP_DIRECTORY)
if I_DE_ENERGY_DUMP:
    I_DE_ENERGY_DUMP_BASE_PATH = Path(I_DE_ENERGY_DUMP_DIRECTORY)
else:
    I_DE_ENERGY_DUMP_DIRECTORY = None


SESSION_TIMEOUT = 900
SESSION_AUTO_REFRESH = True

# Define TypeVars to preserve the signature and return type
C = TypeVar("C", bound="Client")
P = ParamSpec("P")
R = TypeVar("R")
_P = TypeVar("_P", bound=PeriodValue)


def _resolve_range(
    start: datetime | None, end: datetime | None
) -> tuple[datetime, datetime]:
    """Apply defaults, require aware datetimes and return them in Madrid time."""
    # Validate what the caller passed before deriving defaults from it.
    end = datetime.now(LOCAL_TZ) if end is None else as_local(end, "end")
    start = end - timedelta(days=7) if start is None else as_local(start, "start")
    start, end = sorted((start, end), key=lambda x: x.timestamp())
    return start, end


def _trim_periods(periods: list[_P], start: datetime, end: datetime) -> list[_P]:
    """Keep periods fully inside ``[start, end]``, compared by instant."""
    lo, hi = start.timestamp(), end.timestamp()
    return [x for x in periods if x.start.timestamp() >= lo and x.end.timestamp() <= hi]


def auth_required(
    fn: Callable[Concatenate[C, P], Awaitable[R]],
) -> Callable[Concatenate[C, P], Awaitable[R]]:
    @functools.wraps(fn)
    async def _wrap(client: C, *args: P.args, **kwargs: P.kwargs) -> R:
        if client._session_auto_refresh and client._needs_refresh():
            async with client._session_lock:
                # Re-check: another task may have refreshed while we waited
                if client._needs_refresh():
                    await client._refresh_session()

        try:
            ret = await fn(client, *args, **kwargs)
        except ClientError:
            client._session_doubtful = True
            raise

        client._last_activity_ts = datetime.now()
        client._session_doubtful = False
        return ret

    return _wrap


_ISSUES_URL = "https://github.com/ldotlopez/ideenergy/issues"


def _warn_unexpected(method: str, url: str, data: Any) -> None:
    """Warn when a response does not match the spec, so that it gets reported.

    Unknown fields are not reported: new fields are harmless.
    """
    endpoint = spec.find_spec(method, url)
    if endpoint is None:
        return

    findings = [
        x for x in spec.validate(data, endpoint.response) if x.kind != "unknown"
    ]
    if findings:
        # Findings carry paths and type names, never values
        details = "; ".join(
            f"{x.path or '<root>'}: {x.kind}" + (f" ({x.detail})" if x.detail else "")
            for x in findings
        )
        LOGGER.warning(
            f"Unexpected response from the {endpoint.name} endpoint ({details}). "
            f"Please report it at {_ISSUES_URL}"
        )


class Client:
    _HEADERS = {
        "Content-Type": "application/json; charset=utf-8",
        "esVersionNueva": "1",
        "idioma": "es",
        "movilAPP": "si",
        "tipoAPP": "ios",
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 11_4_1 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15G77"
        ),
    }

    # POST /consumidores/rest/loginNew/login HTTP/2
    # Host: www.i-de.es
    # User-Agent: Mozilla/5.0 (X11; Linux x86_64; rv:145.0) Gecko/20100101 Firefox/145.0
    # Accept: application/json, text/plain, */*
    # Accept-Language: es-ES,es;q=0.8,en-US;q=0.5,en;q=0.3
    # Accept-Encoding: gzip, deflate, br, zstd
    # dispositivo: desktop
    # AppVersion: v2
    # Content-Type: application/json; charset=UTF-8
    # Content-Length: 104
    # Origin: https://www.i-de.es
    # Connection: keep-alive
    # Cookie: [redacted]
    # Sec-Fetch-Dest: empty
    # Sec-Fetch-Mode: cors
    # Sec-Fetch-Site: same-origin
    # Priority: u=0
    # Pragma: no-cache
    # Cache-Control: no-cache
    # TE: trailers
    #
    # _HEADERS = {
    #     "dispositivo": "desktop",
    #     "AppVersion": "v2",
    #     "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:145.0) Gecko/20100101 Firefox/145.0",
    # }

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str | None = None,
        contract: str | None = None,
        logger: logging.Logger | None = None,
        session_timeout: timedelta | int = SESSION_TIMEOUT,
        session_auto_refresh: bool = SESSION_AUTO_REFRESH,
        user_token: str | None = None,
    ) -> None:
        """Give ``password``, ``user_token`` or both.

        ``user_token`` is the token i-DE returns after each login ("remember
        me", ``uCcr``). When given, logins use it instead of the password; see
        the ``user_token`` property and docs/2fa-flow.md.
        """
        if not password and not user_token:
            raise ValueError("A password or a user token is required")

        if not isinstance(session_timeout, timedelta):
            session_timeout = timedelta(seconds=session_timeout)

        self._sess = session
        self._username = username
        self._password = password
        self._user_token = user_token or None
        self._contract = contract
        self._session_timeout = timedelta(seconds=session_timeout.total_seconds() * 0.9)
        self._session_auto_refresh = session_auto_refresh

        self._last_activity_ts: datetime | None = None
        self._session_doubtful = False
        self._session_lock = asyncio.Lock()

    def __str__(self) -> str:
        return f"{self.username}" + (f"/{self.contract}" if self.contract else "")

    def __repr__(self) -> str:
        return (
            f"<ideenergy.Client "
            f"username={self.username}, "
            f"contract={self.contract or '(none)'}>"
        )

    #
    # Some properties
    #

    @property
    def username(self) -> str:
        return self._username

    @property
    def password(self) -> str | None:
        return self._password

    @property
    def user_token(self) -> str | None:
        """The latest user token: the one given, or the one the last login returned.

        It replaces the password in later logins. Store it to create new clients
        with it; it changes rarely (it did not change between two logins).
        """
        return self._user_token

    @property
    def contract(self) -> str | None:
        return self._contract

    @property
    def is_logged(self) -> bool:
        return not self._expired_by_clock() and not self._session_doubtful

    def _expired_by_clock(self) -> bool:
        if not self._last_activity_ts:
            return True

        return datetime.now() - self._last_activity_ts >= self.session_timeout

    def _needs_refresh(self) -> bool:
        return self._expired_by_clock() or self._session_doubtful

    @property
    def session_timeout(self) -> timedelta:
        return self._session_timeout

    @property
    def session_auto_refresh(self) -> bool:
        return self._session_auto_refresh

    #
    # Requests
    #

    async def _request(self, method: str, url: str, **kwargs) -> aiohttp.ClientResponse:
        headers = kwargs.get("headers", {})
        headers.update(self._HEADERS)
        kwargs["headers"] = headers

        resp = await self._sess.request(method, url, **kwargs)

        if resp.status != 200:
            LOGGER.error(f"{self}: {method} URL '{url}' failed (status={resp.status})")
            raise RequestFailedError(resp)

        LOGGER.debug(f"{self}: {method} URL '{url}' success (status={resp.status})")
        return resp

    async def request_bytes(self, method: str, url: str, **kwargs) -> bytes:
        resp = await self._request(method, url, **kwargs)
        buff = await resp.content.read()

        if I_DE_ENERGY_DUMP and url.startswith(_REST_BASE_URL):
            dump = I_DE_ENERGY_DUMP_BASE_PATH / (slugify(url) + ".bin")
            dump.parent.mkdir(parents=True, exist_ok=True)
            dump.write_bytes(buff)

        return buff

    async def request_json(
        self, method: str, url: str, encoding: str = "utf-8", **kwargs
    ) -> dict[Any, Any]:
        buff = await self.request_bytes(method, url, **kwargs)
        data = json.loads(buff.decode(encoding))
        return data

    #
    # Methods
    #

    def _login_payload(self, num: str | None = None) -> list[str | None]:
        """The login body: 12 positional values, as the i-DE web sends them.

        ``num`` (position 11) carries the two-factor state; ``None`` on a plain
        login. With fewer values, a login that needs two-factor authentication
        answers HTTP 500. See docs/2fa-flow.md for the meaning of each value.
        """
        # A user token replaces the password, which is then sent as "00000000"
        token = self._user_token
        return [
            self.username,
            "00000000" if token else self.password,
            None,  # reCAPTCHA token
            "Android 6.0",  # OS
            "Móvil",  # device
            "Chrome 119.0.0.0",  # browser
            "0",  # codSolicitud
            token or "",  # uCcr: the user token
            "s",  # remember me
            None,  # Google token
            None,  # Apple token
            num,
        ]

    async def _post_login(self, num: str | None = None) -> dict[str, Any]:
        await self.request_bytes("GET", _BASE_URL)
        data = await self.request_json(
            "POST", _LOGIN_ENDPOINT, json=self._login_payload(num)
        )
        if not isinstance(data, dict):
            LOGGER.error(f"{self}: auth failed, invalid data")
            raise InvalidData(data)

        _warn_unexpected("POST", _LOGIN_ENDPOINT, data)
        return data

    @staticmethod
    def _two_factor_challenge(data: dict[str, Any]) -> TwoFactorChallenge | None:
        """The challenge in a ``userExpired`` answer, if it allows an SMS."""
        num, phone = data.get("num"), data.get("userTfno")
        if isinstance(num, str) and num and isinstance(phone, str) and phone:
            return TwoFactorChallenge(num=num, masked_phone=phone)
        return None

    async def _finish_login(self, data: dict[str, Any]) -> None:
        """Handle a login answer: raise on failure, start the session on success."""
        success = data.get("success", "")

        if success == "userExpired":
            if challenge := self._two_factor_challenge(data):
                LOGGER.warning(f"{self}: auth needs a two-factor (SMS) code")
                raise TwoFactorRequiredError(data, challenge)

            LOGGER.error(f"{self}: auth failed, user expired")
            raise UserExpiredError(data)

        if success != "true":
            LOGGER.error(f"{self}: auth failed, no success")
            raise CommandError(data)

        self._last_activity_ts = datetime.now()
        self._session_doubtful = False
        LOGGER.debug(f"{self}: succesfully authenticaded")
        self._update_user_token(data.get("uCcr"))

        if self._contract:
            await self.select_contract(self._contract)

    def _update_user_token(self, token: Any) -> None:
        # An empty token keeps the current one: old logins answered "" and
        # dropping it would leave a token-only client without credentials
        if not isinstance(token, str) or not token or token == self._user_token:
            return

        LOGGER.debug(
            f"{self}: user token " + ("changed" if self._user_token else "received")
        )
        self._user_token = token

    async def login(self) -> None:
        """Log in, with the user token if there is one, else with the password.

        Raises ``TwoFactorRequiredError`` when i-DE asks for an SMS code: pass
        its ``challenge`` to ``request_two_factor_code()``, then the code to
        ``submit_two_factor_code()``.
        """
        await self._finish_login(await self._post_login())

    async def request_two_factor_code(
        self, challenge: TwoFactorChallenge
    ) -> TwoFactorChallenge:
        """Ask i-DE to send the SMS code. Also resends it.

        Returns the new challenge, to use in a later resend.
        """
        async with self._session_lock:
            data = await self._post_login(challenge.num)

        if data.get("success") == "true":
            # Not seen: i-DE no longer asks for the code
            LOGGER.warning(f"{self}: two-factor no longer required, logged in")
            await self._finish_login(data)
            return challenge

        if data.get("success") != "userExpired" or not (
            new_challenge := self._two_factor_challenge(data)
        ):
            LOGGER.error(f"{self}: two-factor code could not be sent")
            raise UserExpiredError(data)

        LOGGER.info(f"{self}: two-factor code sent by SMS")
        return new_challenge

    async def submit_two_factor_code(self, code: str) -> None:
        """Check the SMS code and complete the login.

        Raises ``InvalidTwoFactorCodeError`` when i-DE rejects the code.
        """
        code = code.strip()
        if not (len(code) == 6 and code.isdigit()):
            raise ValueError("The two-factor code must be 6 digits")

        async with self._session_lock:
            data = await self.request_json(
                "POST",
                _TWO_FACTOR_CHECK_ENDPOINT,
                json={"usuario": self.username, "codigo": code},
            )
            if not isinstance(data, dict):
                LOGGER.error(f"{self}: two-factor check failed, invalid data")
                raise InvalidData(data)
            _warn_unexpected("POST", _TWO_FACTOR_CHECK_ENDPOINT, data)

            num = data.get("num")
            if data.get("success") != "true" or not isinstance(num, str) or not num:
                LOGGER.error(f"{self}: two-factor code rejected")
                raise InvalidTwoFactorCodeError(data)

            LOGGER.info(f"{self}: two-factor code accepted")
            await self._finish_login(await self._post_login(num))

    # async def verify_is_logged(self) -> bool:
    #     sess_info = await self.renew_session()
    #     return bool(sess_info.get("usSes"))

    async def keepalive(self) -> dict:
        """Raw keepalive request. Updates the session clock from the answer."""
        ret = await self.request_json("POST", _KEEP_SESSION)
        _warn_unexpected("POST", _KEEP_SESSION, ret)
        usses = ret.get("usSes") if isinstance(ret, dict) else None

        if isinstance(usses, str) and usses:
            self._last_activity_ts = datetime.now()
            self._session_doubtful = False
            self._check_announced_lifetime(ret)
        elif usses == "":
            self._last_activity_ts = None

        return ret

    def _check_announced_lifetime(self, ret) -> None:
        if not isinstance(ret, dict) or "total" not in ret:
            return
        try:
            announced = int(ret["total"])
        except (TypeError, ValueError):
            return

        if announced != SESSION_TIMEOUT:
            LOGGER.warning(
                f"The server announces a session lifetime of {announced} s while "
                f"the library assumes {SESSION_TIMEOUT} s. "
                f"Please report it at {_ISSUES_URL}"
            )

    async def _refresh_session(self) -> None:
        """Keep the session alive or log in again. The caller holds the lock."""
        if self._expired_by_clock():
            await self.login()
            return

        data = await self.keepalive()
        usses = data.get("usSes") if isinstance(data, dict) else None
        if not isinstance(usses, str) or not usses:
            LOGGER.debug(f"{self}: session is gone, logging in again")
            await self.login()
            return

        LOGGER.debug(f"{self}: session renewed")

    async def renew_session(self) -> None:
        async with self._session_lock:
            await self._refresh_session()

    @auth_required
    async def is_icp_ready(self) -> bool:
        data = await self.request_json("POST", _ICP_STATUS_ENDPOINT)
        if ret := data.get("icp", "") == "trueConectado":
            LOGGER.debug(f"{self}: ICP is ready")
        else:
            LOGGER.debug(f"{self}: ICP is NOT ready")

        return ret

    @auth_required
    async def get_contract_details(self) -> dict[str, Any]:
        data = await self.request_json("GET", _CONTRACT_DETAILS_ENDPOINT)
        if not data.get("codContrato", False):
            LOGGER.error(f"{self}: contract details fetch failed")
            raise InvalidData(data)

        LOGGER.debug(f"{self}: contract details fetched")
        return data

    @auth_required
    async def get_contracts(self) -> list[dict[str, Any]]:
        data = await self.request_json("GET", _CONTRACTS_ENDPOINT)

        if not data.get("success", False):
            LOGGER.error(f"{self}: contract list fetch failed")
            raise CommandError(data)

        LOGGER.debug(f"{self}: contract list fetched")

        # Listing the contracts undoes the selection (see docs/api.md): select
        # it again. If that fails, the error is raised: data requests would fail
        if self._contract:
            await self.select_contract(self._contract)

        return data["contratos"]

    @auth_required
    async def select_contract(self, contract_id: str) -> None:
        data = await self.request_json(
            "GET", _CONTRACT_SELECTION_ENDPOINT + contract_id
        )
        if not data.get("success", False):
            LOGGER.error(f"{self}: contract select failed")
            raise InvalidContractError(contract_id)

        LOGGER.debug(f"{self}: contract '{contract_id}' selected")
        self._contract = contract_id

    @auth_required
    async def get_measure(self) -> Measure:
        LOGGER.info(f"{self}: requesting data to the ICP, may take up to a minute.")
        data = await self.request_json("GET", _MEASURE_ENDPOINT)

        if not data.get("codSolicitudTGT"):
            LOGGER.error(f"{self}: measure request failed")
            raise CommandError(data)

        ret = Measure(
            accumulate=int(data["valLecturaContador"]),
            instant=float(data["valMagnitud"]),
        )
        LOGGER.debug(f"{self}: measure fetched succesfully")

        return ret

    @auth_required
    async def get_historical_consumption(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> HistoricalConsumption:
        start, end = _resolve_range(start, end)
        url = _CONSUMPTION_PERIOD_ENDPOINT.format(start=start, end=end)

        data = await self.request_json("GET", url, encoding="iso-8859-1")

        ret = parsers.parse_historical_consumption(data)
        ret.periods = _trim_periods(ret.periods, start, end)

        LOGGER.debug(f"{self}: historical consumption fetched succesfully")

        return ret

    @auth_required
    async def get_in_progress_consumption(self) -> InProgressConsumption:
        LOGGER.info(f"{self}: requesting data to the ICP, may take up to a minute.")
        data = await self.request_json("GET", _CONSUMPTION_IN_PROGRESS_ENDPOINT)
        ret = parsers.parse_in_progress_consumption(data)
        return ret

    @auth_required
    async def get_historical_generation(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> HistoricalGeneration:
        start, end = _resolve_range(start, end)
        url = _GENERATION_PERIOD_ENDPOINT.format(start=start, end=end)

        data = await self.request_json("GET", url, encoding="iso-8859-1")
        ret = parsers.parse_historical_generation(data)
        ret.periods = _trim_periods(ret.periods, start, end)

        LOGGER.debug(f"{self}: historical generation fetched succesfully")

        return ret

    # @auth_required
    # async def _get_historical_generic_data(
    #     self, url_template: str, start: datetime, end: datetime
    # ) -> Dict[Any, Any]:
    #     start = min([start, end])
    #     end = max([start, end])
    #     url = url_template.format(start=start, end=end)

    #     data = await self.request_json("GET", url, encoding="iso-8859-1")

    #     base_date = datetime(start.year, start.month, start.day)
    #     ret = parsers.parser_generic_historical_data(data, base_date)

    #     return ret

    @auth_required
    async def get_historical_power_demand(self) -> HistoricalPowerDemand:
        @auth_required
        async def _get_available_interval(client):
            url = _POWER_DEMAND_LIMITS_ENDPOINT

            data = await client.request_json("GET", url)
            assert data.get("resultado") == "correcto"

            return data

        limits = await _get_available_interval(self)
        if limits.get("resultado") != "correcto":
            raise CommandError(limits)

        # range can't be wider than a year
        limits["fecMin"] = (
            datetime.strptime(limits["fecMax"], "%d-%m-%Y%H:%M:%S")
            - timedelta(days=365)
        ).strftime("%d-%m-%Y%H:%M:%S")

        url = _POWER_DEMAND_PERIOD_ENDPOINT.format(**limits)
        data = await self.request_json("GET", url)

        ret = parsers.parse_historical_power_demand_data(data)

        LOGGER.debug(f"{self}: historical power demand fetched succesfully")

        return ret


class ClientError(Exception):
    pass


class RequestFailedError(ClientError):
    def __init__(self, response):
        self.response = response

    def __str__(self):
        return (
            f"Invalid response for '{self.response.url}': "
            f"{self.response.status} - {self.response.reason}"
        )


class CommandError(ClientError):
    def __init__(self, data):
        self.data = data

    def __str__(self):
        return f"Command not succesful: {self.data!r}"


class InvalidData(ClientError):
    def __init__(self, data):
        self.data = data

    def __str__(self):
        return f"Invalid data from server: {self.data!r}"


class InvalidContractError(ClientError):
    def __init__(self, data):
        self.data = data

    def __str__(self):
        return f"Invalid contract code: {self.data!r}"


class UserExpiredError(ClientError):
    def __init__(self, data):
        self.data = data

    def __str__(self):
        return f"User expired: {self.data!r}"


@dataclass(frozen=True, slots=True)
class TwoFactorChallenge:
    """State of a pending two-factor (SMS) login.

    ``num`` is an opaque value from i-DE that changes at every step.
    ``masked_phone`` is the phone the SMS goes to, with all but the last
    digits hidden by i-DE.
    """

    num: str
    masked_phone: str

    def __repr__(self) -> str:
        return f"TwoFactorChallenge(masked_phone={self.masked_phone!r})"


class TwoFactorRequiredError(UserExpiredError):
    """i-DE asks for an SMS code. Continue with ``challenge``.

    Subclass of ``UserExpiredError``, which callers already handled as
    "the user must act on the i-DE website".
    """

    def __init__(self, data, challenge: TwoFactorChallenge):
        super().__init__(data)
        self.challenge = challenge

    def __str__(self):
        return "Two-factor (SMS) authentication required"


class InvalidTwoFactorCodeError(ClientError):
    """i-DE rejected the SMS code."""

    def __init__(self, data):
        self.data = data

    @property
    def attempts_left(self) -> int | None:
        """Attempts left, computed as the i-DE web does. Not verified."""
        try:
            used = int(self.data.get("numAccesos"))
        except (AttributeError, TypeError, ValueError):
            return None
        return 0 if used <= 0 else max(0, 3 - used)

    def __str__(self):
        return "Two-factor code rejected"


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", value.lower())
