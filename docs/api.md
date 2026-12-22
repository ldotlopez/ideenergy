# The i-DE private API: what we know

i-DE does not document this API. Everything here comes from reverse engineering,
so each statement carries a status:

| Status | Meaning |
|---|---|
| **Confirmed** | Seen repeatedly in real responses, or relied on in production |
| **Observed** | Seen once or a few times in real responses |
| **Suspected** | Hypothesis, code comment or inference. Not verified |

"From the code" describes what this library does, not what i-DE does.

Last updated: 2026-12-11. Never add credentials, contract numbers, CUPS or other
personal data to this file.

## Basics

Base URL: `https://www.i-de.es/consumidores/rest`

From the code: the library identifies itself as the mobile app (`movilAPP`,
`tipoAPP: ios`, an iPhone `User-Agent`). Historical data is decoded as
ISO-8859-1.

## Failures come in two shapes

| Shape | In the library | Status |
|---|---|---|
| HTTP status other than 200 | `RequestFailedError` | Confirmed |
| HTTP 200 with a body that reports failure | `CommandError` and others | Confirmed |

The same operation can fail either way (see the meter reading).

## Login and session

### Login: `POST loginNew/login/`

| Statement | Status |
|---|---|
| Success is `success: "true"` | Confirmed |
| `success: "userExpired"` with `userTfno` means two-factor (SMS) authentication is required, when the payload has 12 values (2026-12-11, see [2fa-flow.md](2fa-flow.md)) | Confirmed |
| The web sends a 12-value payload; the library sends 10. The full SMS flow is in [2fa-flow.md](2fa-flow.md) | Confirmed |
| With the library's 10-value payload, a login that requires two-factor authentication answers HTTP 500 `server error` (2026-12-11, 1 capture). i-DE also returns 5xx for unrelated reasons | Confirmed |
| It has answered `{"captcha": "false"}` instead of logging in ([#10](https://github.com/ldotlopez/ideenergy/issues/10), 2024) | Observed |
| Several logins close together do not necessarily trigger two-factor authentication: 5 in about 6 hours (2026-12-08) | Observed |
| i-DE support stated that more than 6 logins a week require an SMS code (reported by a user, 2025-10, ha-ideenergy#83). The observation above does not fit it | Suspected |
| Accounts can be blocked for heavy API use (reported by users, ha-ideenergy#77) | Observed |
| The contract is selected per session (`GET cto/seleccion/{id}`) | Confirmed |
| Listing the contracts (`cto/listaCtos/`) after selecting one breaks the session for data: contract details answer 500, consumption and power demand 403. Listing them before selecting works (2026-12-11, 2 failures out of 2, then 1 success with the order changed) | Observed |
| Selecting the contract again after listing restores data requests: contract details and consumption answered 200 (2026-12-11, 1 run with the client's re-selection) | Observed |
| The cause is that the listing undoes the selection | Suspected |

Because of that, when a contract is selected, `get_contracts()` selects it again
after listing them. If selecting fails, it raises the error.

### Keepalive: `POST loginNew/mantenerSesion/`

Measured on 2026-12-11 with `--check-auth-validity all` (one run, 2 logins).

| Statement | Status |
|---|---|
| A live session answers `{"total": "900", "usSes": "<id>", "aviso": "15"}` | Observed |
| A dead session answers **HTTP 200** with `{"usSes": ""}`, so it does not raise an error | Observed |
| An idle session lives between 12 and 15 minutes, which fits `total: 900` (seconds) | Observed |
| Any successful request extends the session: one stayed alive 30 minutes after login with requests every 12 minutes or less | Observed |
| The keepalive extends the session by 13.5 to 15 minutes | Observed |
| A dead session answers data requests (`cto/listaCtos/`) with **HTTP 500** and the body `"server error"`, not 401 or 403. It looks like any other server error: only the keepalive tells them apart | Observed |
| Calls every 3 minutes were answered with HTTP 200 for about 6 hours (bodies not checked) | Observed |
| `aviso` (15) is for the web UI: how long before expiry to warn the user that the session is about to end. Unit unknown | Suspected |
| There is no absolute maximum session lifetime | Suspected, not measured |

From the code: the library's session clock counts from the last successful
authenticated request (or login, or live keepalive), not from the login. The
session is considered alive for 810 s (90% of 900 s) after that. With
`session_auto_refresh` (default), a request made when the clock has expired
logs in again; when the clock is fresh but the previous request failed with a
client error (the session is doubtful), a keepalive is sent first, and a login
unless it answers a non-empty `usSes`. `renew_session()` does the same check on
demand, regardless of `session_auto_refresh`. `keepalive()` is the raw request.
Each refresh is one attempt: errors are raised, not retried. Concurrent calls
share one login.

## Meter reading: `GET escenarioNew/obtenerMedicionOnline/24`

i-DE contacts the meter while the request waits.

| Statement | Status |
|---|---|
| It is slow and fails often | Confirmed |
| It succeeded after about 63 s (2026-12-10) | Observed |
| Success includes `codSolicitudTGT`, `valLecturaContador` (kWh, integer) and `valMagnitud` | Confirmed |
| It can fail with HTTP 200 and no `codSolicitudTGT`, after about 2 minutes. The next request in the same session worked (2026-12-10) | Observed |
| It can fail with HTTP 403, after 2 to 8 seconds, even right after logging in (2026-12-08) | Observed |
| A 403 here means "the meter could not be read", not "the session is invalid" | Suspected |
| After a 403 here, the other requests of the session are rejected until logging in again (seen through the Home Assistant integration; no log was kept) | Observed |

The last two statements contradict each other and are **the main open question**.
To settle it: in one session, request historical data, read the meter until it
answers 403, then request historical data again without logging in.

## Historical consumption: `GET consumoNew/obtenerDatosConsumoDH/{from}/{to}/horas/USU/`

| Statement | Status |
|---|---|
| Dates are `dd-mm-yyyy`; the response has one value per hour, in Wh | Confirmed |
| Data is published with a delay, usually 24 to 48 hours | Confirmed |
| Hours not published yet are left out, not sent as 0 or null. Both responses seen ended at midnight (2026-12-08 and 2026-12-10) | Observed |
| The same holds when a day is only partly published | Suspected |
| Hours are consecutive elapsed hours, so days with a DST change have 23 or 25 | Suspected |

## Historical generation: `GET consumoNew/obtenerDatosGeneracionPeriodo/...`

| Statement | Status |
|---|---|
| Hours without data are `null`; `0.00` also appears (one recorded response) | Observed |
| `0.00` is always a real reading, never a placeholder | Suspected |
| Accounts without generation get HTTP 403 ([#11](https://github.com/ldotlopez/ideenergy/issues/11)). A 403 therefore does not always mean a session problem | Observed |

## Request and response reference

Paths are relative to the base URL. All methods and parameters are taken from
the code. Response examples show **only the fields the library reads**, with
invented values; "Ignored" lists other fields known to be sent. "Passed through"
means the library returns the data without interpreting it.

The machine-readable version of this section is `ideenergy/spec.py`: when they
disagree, `spec.py` wins. Check it against the live API with:

```bash
python -m ideenergy --check-spec [--contract CODE] [--include-meter]
```

It logs in once, calls each endpoint once through the library (so the parsers are
checked too), and writes `spec-report-<date>/report.md`: missing fields, changed
types and unknown fields, by name only, never values. Endpoints that contact the
meter are skipped unless `--include-meter` is given. Run it by hand before each
release; it needs real credentials, so it never runs in CI.

Dates in paths are Europe/Madrid, formatted `dd-mm-yyyy`.

### Common headers

Sent on every request:

| Header | Value |
|---|---|
| `Content-Type` | `application/json; charset=utf-8` |
| `esVersionNueva` | `1` |
| `idioma` | `es` |
| `movilAPP` | `si` |
| `tipoAPP` | `ios` |
| `User-Agent` | An iPhone Safari string |

Whether each one is required is not known. The session is carried by cookies, so
all requests must share one cookie jar.

### `POST loginNew/login/`

The library first does `GET https://www.i-de.es` (response ignored).

The body is a JSON array of 12 positional values, as the i-DE web sends them
(meaning of each one in [2fa-flow.md](2fa-flow.md)). Position 11 is the
two-factor `num`, `null` on a plain login:

```json
["<username>", "<password>", null, "Android 6.0", "Móvil",
 "Chrome 119.0.0.0", "0", "", "s", null, null, null]
```

```json
{"success": "true"}
```

`success` is a string. `uCcr` is the user token (see "Remembered login" in
[2fa-flow.md](2fa-flow.md)); a login with it sends `"00000000"` as password and
the token at position 7. Ignored: `redirect`, `zona`, `idioma`. When
two-factor authentication is required: `success: "userExpired"` with
`message`, `userTfno`, `num` and `sol` (ignored).

### `POST usuarioNew/activarUsuarioCaducado/`

Checks the SMS code: body `{"usuario": "<username>", "codigo": "<6 digits>"}`.
Answers `{"success": "true", "numAccesos": "0", "num": "<opaque>"}`; the login
is then completed with that `num`. See [2fa-flow.md](2fa-flow.md).

### `POST loginNew/mantenerSesion/`

No parameters, no body.

```json
{"total": "900", "usSes": "<id>", "aviso": "15"}
```

Passed through. The client reads `usSes` (whether the session is alive) and
`total` (on a live session it warns if it differs from the library's default
session timeout, 900 s).

### `GET cto/listaCtos/`

No parameters.

```json
{"success": true, "contratos": [{"codContrato": "123456789"}]}
```

`success` is a boolean here. Each contract is passed through; the command line
reads `codContrato`, and the Home Assistant integration also reads `cups` and
`direccion`. **List them before selecting a contract**: listing them afterwards
breaks the session (see "Login and session"). Ignored: `columnaAlias`, and in each
contract `alias`, `tipo`, `tipUsoEnergiaCorto`, `tipUsoEnergiaLargo`,
`estContrato`, `esTelegestionado`, `presion`, `fecUltActua`, `esTelemedido`,
`tipSisLectura`, `estadoAlta`.

### `GET cto/seleccion/{contract}`

`{contract}` is a `codContrato`.

```json
{"success": true}
```

A false or missing `success` raises `InvalidContractError`. Ignored: `redirect`.

### `GET detalleCto/detalle/`

No parameters: it describes the selected contract.

```json
{"codContrato": 123456789, "cups": "ES0000000000000000XY",
 "listContador": [{"tipMarca": "ZIV"}]}
```

Passed through. The library only checks that `codContrato` is present; the
Home Assistant integration reads `cups` and `listContador[0].tipMarca`.
Ignored: many fields, including holder name, ID number, address, phone, e-mail
and bank account. **Treat this response as sensitive.**

### `GET escenarioNew/obtenerMedicionOnline/24`

No parameters. The meaning of the final `24` is not known.

```json
{"codSolicitudTGT": "012345678901", "valLecturaContador": "43167",
 "valMagnitud": "158.64"}
```

`codSolicitudTGT` is only checked for presence. `valLecturaContador` is the
meter reading in kWh; `valMagnitud` the instant power demand (unit not
verified). Ignored: `valInterruptor`, `valEstado`.

### `GET consumoNew/obtenerDatosConsumoDH/{from}/{to}/horas/USU/`

`{from}` and `{to}` are `dd-mm-yyyy`. Default range: the last 7 days. The meaning
of `horas/USU` is not known.

```json
[{"fechaDesde": "08-11-2023",
  "periodos": ["Periodo Punta", "Periodo Llano", "Periodo Valle"],
  "total": 488.0,
  "totalesPeriodosTarifarios": [1.0, 2.0, 3.0],
  "valores": [699.0, 301.0],
  "valoresPeriodosTarifarios": [[null, null, null], [null, null, null]]}]
```

`valores[i]` is the hour `i` counted from `fechaDesde` at 00:00. The library
drops hours outside the requested instants. Ignored: `cups`, `fechaHasta`,
`maximo`, `posicionMaximo`, `periodoTarifarioMaximo`, `anomalias`.

### `GET consumoNew/obtenerDatosGeneracionPeriodo/fechaInicio/{from}00:00:00/fechaFinal/{to}00:00:00/`

`{from}` and `{to}` are `dd-mm-yyyy`.

```json
{"fechaPeriodo": "08-11-202300:00:00",
 "y": {"data": [[{"valor": "0.00"}, null]]}}
```

`y.data[0][i]` is the hour `i` from `fechaPeriodo` at 00:00. `null` or
unparseable entries are dropped. Ignored: `periodoMuestra`, `acumulado`,
`acumuladoCO2`, `consumoMedio`, `consumoMaximo` and related summaries, the
other keys of `y`, and `tipo` and `excluido` in each entry.

### `GET consumoNew/obtenerConsumoEnCurso/`

No parameters.

```json
{"fechas": ["2025-08-11 01", "2025-08-11 02"], "consumos": [4, 5]}
```

Each label is the end of an hour. Without data (seen between 00:00 and 01:00,
per a code comment) it answers `{"mensaje": "No existen datos disponibles"}`.
Ignored: `generacion`.

### `GET consumoNew/obtenerLimitesFechasPotencia/`

No parameters.

```json
{"resultado": "correcto", "fecMin": "01-03-202100:00:00",
 "fecMax": "30-11-202523:00:00"}
```

The library replaces `fecMin` with `fecMax` minus 365 days, as the range cannot
be wider than a year. Ignored: `resultadoMensaje`.

### `GET consumoNew/obtenerPotenciasMaximasRangoV2/{fecMin}/{fecMax}`

Both parameters use the format `dd-mm-yyyyHH:MM:SS`.

```json
{"potMaxMens": [[{"name": "01/10/2024 14:15", "y": 3300}]]}
```

On error: `{"resultado": "error"}`. Ignored: `potCont` (contracted power
periods), `resultado` and `resultadoMensaje` on success, and `x` in each
entry.

### `POST rearmeICP/consultarEstado`

No parameters, no body.

```json
{"icp": "trueConectado"}
```

Any other value means the ICP is not ready.

## Open questions

1. Does listing the contracts undo the contract selection, or does it break the
   session in some other way that selecting again happens to fix?
2. Does a 403 on the meter reading invalidate the session?
3. Is there an absolute maximum session lifetime, even when kept alive?
4. What triggers two-factor authentication? (How the login answers: see 2fa-flow.md.)
5. What does a partly published day look like?
