# ideenergy

[🇪🇸 Español](https://github.com/ldotlopez/ideenergy/blob/main/README.md) · 🇬🇧 English

Programmatic access to consumer electricity data from [i-DE](https://www.i-de.es/) (Iberdrola's Spanish distribution company).

<!-- Code and releases -->

[![PyPI](https://img.shields.io/pypi/v/ideenergy?logo=pypi&logoColor=white)](https://pypi.org/project/ideenergy/)
[![Python](https://img.shields.io/pypi/pyversions/ideenergy?logo=python&logoColor=white)](https://pypi.org/project/ideenergy/)
[![Release](https://img.shields.io/github/v/release/ldotlopez/ideenergy?include_prereleases&logo=github)](https://github.com/ldotlopez/ideenergy/releases)
[![License](https://img.shields.io/github/license/ldotlopez/ideenergy)](https://github.com/ldotlopez/ideenergy/blob/main/LICENSE)

<!-- Workflows -->

[![CI](https://img.shields.io/github/actions/workflow/status/ldotlopez/ideenergy/ci.yml?branch=main&label=CI&logo=githubactions&logoColor=white)](https://github.com/ldotlopez/ideenergy/actions/workflows/ci.yml)
[![Release workflow](https://img.shields.io/github/actions/workflow/status/ldotlopez/ideenergy/release.yml?label=release&logo=githubactions&logoColor=white)](https://github.com/ldotlopez/ideenergy/actions/workflows/release.yml)

<!-- Sponsors -->

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-zepolson-FFDD00?logo=buymeacoffee&logoColor=black)](https://www.buymeacoffee.com/zepolson)

> **Disclaimer:** unofficial project. Not affiliated with, endorsed or sponsored by Iberdrola or i-DE.
> It relies on the private API behind i-DE's website/app, which may change or break without notice.

## ⚠️ Before you start: the API is very restrictive

The i-DE API is heavily rate-limited and **abusive usage can get your account locked**.

- Make as few calls as possible; no loops or aggressive retries.
- Reuse a single session (one `login`) for all your queries.
- `get_measure()` and `get_in_progress_consumption()` query the ICP (meter) and can take up to a minute.
- For development and testing use `MockClient` (see below) instead of the real API.

## Installation

Requires Python 3.11 or later.

```bash
pip install ideenergy
# or with uv
uv add ideenergy
```

## Command line

```bash
export I_DE_ENERGY_USERNAME="your-username"
export I_DE_ENERGY_PASSWORD="your-password"   # a .env file works too

ideenergy --list-contracts
ideenergy --get-measure
ideenergy --get-historical-consumption --start 2026-01-01 --end 2026-01-07
```

Main options: `--contract`, `--list-contracts`, `--get-measure`, `--get-historical-consumption`,
`--get-historical-generation`, `--get-historical-power-demand`, `--get-in-progress-consumption`,
`--start` / `--end` (ISO 8601, Madrid time unless an offset is given; last 7 days by default). `-u/--username` and `-p/--password` are also accepted.

`--check-spec` checks the live API against the spec (`ideenergy/spec.py`, explained in `docs/api.md`): one login and each endpoint once, waiting `--request-delay` seconds between requests (15 by default). Endpoints that contact the meter are only checked with `--include-meter`. It writes `report.md` to `--report-directory` with missing, retyped and new fields, never values. Run it by hand before each release.

> `--trace-http-requests` is for debugging only: it dumps all traffic, **including your password and session cookies**.
> `--check-auth-validity` runs for hours and logs in once per scenario: don't use it against the real API unless you know what you are doing.

`--check-auth-validity [lifetime|keepalive|all]` measures how sessions expire, with one login per scenario. `lifetime` makes requests separated by waits that grow by `--step-minutes` (3 by default) until one fails: it tells how long an idle session lives and whether requests extend it. `keepalive` calls the keepalive with waits that start just below that lifetime and grow by `--precision-minutes` (1.5 by default): it tells whether, and by how much, the keepalive extends the session. With `all` the lifetime comes from `lifetime`; with `keepalive` alone, give it with `--lifetime-minutes`. No wait exceeds `--max-wait-minutes` (60 by default). An absolute maximum lifetime is not measured. It writes `report.md` and `requests.jsonl` to `--report-directory`, with response data redacted; review them before sharing. If a login fails (i.e. two-factor authentication), it stops without retrying.

## Quickstart

```python
import asyncio
import aiohttp
import ideenergy


async def main():
    async with aiohttp.ClientSession() as session:
        client = ideenergy.Client(
            session=session,
            username="your-username",
            password="your-password",
        )

        # If you have several contracts, pick one
        # contracts = await client.get_contracts()
        # await client.select_contract(contracts[0]["codContrato"])

        # Current meter reading (accumulated kWh and instant kW)
        measure = await client.get_measure()
        print(measure.accumulate, measure.instant)

        # Historical consumption (last 7 days by default)
        history = await client.get_historical_consumption()
        for period in history.periods:
            print(period.start, period.end, period.value)


asyncio.run(main())
```

Login happens automatically on the first call and the session renews itself.

### Available methods

| Method | Description |
|---|---|
| `get_contracts()` / `select_contract(id)` | List and select a contract |
| `get_contract_details()` | Details of the selected contract |
| `get_measure()` | Current meter reading (`Measure`) |
| `get_historical_consumption(start, end)` | Historical consumption (`HistoricalConsumption`) |
| `get_in_progress_consumption()` | Consumption of the ongoing period |
| `get_historical_generation(start, end)` | Historical generation (self-consumption) |
| `get_historical_power_demand()` | Power demand (last year) |
| `is_icp_ready()` | Check whether the ICP is available |

Datetimes are timezone-aware: `start`/`end` must carry a timezone (naive values raise `ValueError`), and returned periods are in Europe/Madrid (`ideenergy.LOCAL_TZ`), including DST days (23/25 hours).

Errors: `ClientError` and subclasses (`RequestFailedError`, `CommandError`, `InvalidData`, `InvalidContractError`, `UserExpiredError`, `TwoFactorRequiredError`, `InvalidTwoFactorCodeError`).

### Two-factor authentication (SMS)

When i-DE asks for an SMS code, the login raises `TwoFactorRequiredError`. Its `challenge` gives the masked phone the SMS goes to:

```python
try:
    await client.login()
except ideenergy.TwoFactorRequiredError as e:
    challenge = await client.request_two_factor_code(e.challenge)  # sends the SMS
    await client.submit_two_factor_code(input("Code: "))  # completes the login
```

`request_two_factor_code()` also resends the SMS (with the latest `challenge`). A wrong code raises `InvalidTwoFactorCodeError`, with `attempts_left`. The CLI runs this dialog when started from a terminal. Details in `docs/2fa-flow.md`.

### User token

After each login i-DE returns a user token (its web's "remember me") that replaces the password. `client.user_token` gives the latest one; store it to create new clients without the password:

```python
client = ideenergy.Client(session, "user@example.com", user_token=token)
```

Give a password, a token or both; with a token, the token is used. It is as secret as the password. In the CLI: `--user-token` (or `I_DE_ENERGY_USER_TOKEN`) and `--print-user-token`.

## Developing without hitting the real API

`MockClient` mimics the client using recorded data, no network involved:

```python
client = ideenergy.MockClient(session=None, username="x", password="y")
```

Tests (offline):

```bash
uv sync
uv run python -m unittest discover tests
```

## Useful links

- [Related Home-Assistant component](https://github.com/ldotlopez/ha-ideenergy)
- [Documentation about other distributors](https://www.genbeta.com/web/como-saber-consumo-electrico-tiempo-real-casa) (Spanish)

## Home Assistant

If you want your consumption in Home Assistant, use the
[ha-ideenergy](https://github.com/ldotlopez/ha-ideenergy) integration, built on top of this library.

## License

[GPL-3.0-only](https://github.com/ldotlopez/ideenergy/blob/main/LICENSE)
