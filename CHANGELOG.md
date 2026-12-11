# Changelog

## 3.0.0a3 (2026-12-11)

Two-factor (SMS) authentication and the long-lived user token, from a capture of
the live flow (`docs/2fa-flow.md`, #87).

### Changed

- The login sends the 12 values the i-DE web sends, instead of 10. With 10,
  a login that needs two-factor authentication answered HTTP 500
  (`RequestFailedError`); now it raises `TwoFactorRequiredError`.

### Added

- Two-factor (SMS) authentication (`docs/2fa-flow.md`):
  - `login()` raises `TwoFactorRequiredError` (a subclass of
    `UserExpiredError`) with a `TwoFactorChallenge` when i-DE asks for an SMS
    code.
  - `request_two_factor_code(challenge)` asks i-DE to send the SMS, or to send
    it again, and returns the new challenge.
  - `submit_two_factor_code(code)` checks the code and completes the login. It
    raises `InvalidTwoFactorCodeError` (with `attempts_left`) on a wrong code.
  - The CLI asks whether to send the SMS and then for the code, when run from a
    terminal.
- User token (i-DE's "remember me" token, `uCcr`), an alternative to the
  password:
  - `Client(..., user_token=...)` logs in with it instead of the password.
    `password` is now optional: give a password, a user token or both.
  - The `user_token` property gives the latest token, also after a password
    login or a two-factor login, to store it and create new clients with it.
  - CLI: `--user-token` (or `I_DE_ENERGY_USER_TOKEN`) and `--print-user-token`.
- `keepalive()` logs a warning, asking to report it, when the session lifetime
  announced by the server (`total`, on a live session) differs from the
  library's default session timeout (900 s).

## 3.0.0a2 (2026-12-11)

Session handling rebuilt from measurements of the live API (`docs/api.md`).

### Breaking changes

- `renew_session()` returns `None`: it keeps the session alive with the
  keepalive or logs in again, and raises on failure. The raw keepalive response
  is now returned by the new `keepalive()`.
- `is_logged` follows the session clock, which counts from the last successful
  request, login or keepalive (810 s), and is `False` after a failed request
  until the session is checked again.

### Changed

- With `session_auto_refresh` (default), each authenticated call logs in when
  the clock has expired, and sends a keepalive first when the previous request
  failed, logging in only if the session is gone. One attempt per call: errors
  are raised, never retried. Sessions kept alive are no longer replaced by a
  login every ~13 minutes, and concurrent calls share one login.
- `get_contracts()` selects the client's contract again after listing them:
  listing the contracts breaks data requests until it is selected again.

### Added

- `keepalive()`, the raw keepalive request. It logs a warning, asking to report
  it, when the response does not match the spec (a missing field or a wrong
  type).
- `docs/api.md`: what is known about the private i-DE API, with each statement
  marked as confirmed, observed or suspected.
- CLI: `--check-spec` checks the live API against the spec in
  `ideenergy/spec.py` and writes a report without personal data.
- CLI: `--check-auth-validity [lifetime|keepalive|all]` measures how long an
  idle session lives and whether requests and the keepalive extend it, and
  writes a report ([#81](https://github.com/ldotlopez/ideenergy/issues/81)).

## 3.0.0a1 (2026-12-03)

First 3.x pre-release. Changes are listed against 2.0.0, the last final release.

### Breaking changes

- All datetimes are timezone-aware
  ([#74](https://github.com/ldotlopez/ideenergy/issues/74)). Returned periods
  and instants are Europe/Madrid (`ideenergy.LOCAL_TZ`). `start`/`end` must be
  timezone-aware; naive values raise `ValueError`. Aware values in any zone are
  converted to Madrid time.
- `get_historical_generation` results are trimmed to `[start, end]`, like
  `get_historical_consumption`.
- `Client.__init__`: `user_session_timeout` renamed to `session_timeout`
  (default 300 → 900 seconds) and `auto_renew_user_session` renamed to
  `session_auto_refresh`; the properties are renamed the same way.
- `select_contract(id=...)` renamed to `select_contract(contract_id=...)`.
- `get_credentials`, `get_session` and `sanitize_address` removed from the package.

### Added

- `MockClient` for testing without the i-DE API.
- `get_in_progress_consumption()`, `renew_session()`, `Client.contract`,
  `UserExpiredError`, `LOCAL_TZ`.
- `start`/`end` are optional in the historical methods (default: last 7 days).

### Fixed

- Historical consumption and generation on DST days
  ([#58](https://github.com/ldotlopez/ideenergy/issues/58)): the repeated
  autumn hour was lost and later values shifted one hour; the spring day got a
  non-existent 02:00 hour; multi-day ranges drifted after the change.
- Session timeout used days instead of seconds.
- A reversed `start`/`end` range collapsed instead of being sorted.
- `get_historical_generation` did not require login.
- The `userExpired` login response was never reported.
