# Two-factor authentication (SMS) flow

Status labels as in `api.md`: **Confirmed** (checked against the API),
**Read in the web code** (taken from i-DE's own JavaScript), **Suspected** (not verified).

## Source

Read on 2026-12-11 from the public bundles of the i-DE web app
(`https://www.i-de.es/area-privada/web/`, Angular): `main.e4fbd17a031dffaf.js`
(class with `urlLogin`, the "user service") and the lazy chunk
`6293.82476a3294f797e7.js` (components `app-login` and `app-sms-dialog`). No
request to the account was made to obtain this. The bundles are only served to
browser-like requests (Firefox `User-Agent` and `Accept` headers); `curl`
defaults get an Akamai 503.

The web uses `/area-privada/rest/` as REST base. The library uses
`/consumidores/rest/`, which serves the same endpoints for login, keepalive and
data. Whether it also serves the 2FA endpoints is **Suspected**.

## The login payload

`POST loginNew/login` takes a JSON array of **12** positional values. The web
builds it in `userService.login(L, P, E, k, x, O, m, a, p)`:

| # | Value in the web | Meaning | Library today |
|---|---|---|---|
| 0 | `L` | username | username |
| 1 | `P` | password, or `"00000000"` for a remembered login | password |
| 2 | `E` | reCAPTCHA v3 token, `null` when no captcha is required | `""` |
| 3 | `getSysInfo().os` | OS name | `"Android 6.0"` |
| 4 | `getSysInfo().device` | device type | `"Móvil"` |
| 5 | `getSysInfo().browser` | browser | `"Chrome 119.0.0.0"` |
| 6 | `k` | `codSolicitud`, `"0"` when empty (management requests) | `"0"` |
| 7 | `v` | `uCcr` of a remembered login when the password is `"00000000"`, else `""` | `""` |
| 8 | `x ? "s" : "n"` | "remember me" checkbox | `"s"` |
| 9 | `m` | Google ID token (social login), else `null` | `""` |
| 10 | `a` | Apple token (social login), else `null` | missing |
| 11 | `p` | `num`: the 2FA transaction value, see below. `null` on a plain login | missing |

The library sends only 10 values. **Suspected:** the server reads position 11
only on the two-factor path, so the short array fails there with an index error
and HTTP 500. That would explain why users see a 500 exactly when i-DE asks for
the SMS, and why it goes away after passing the SMS in the app
(ha-ideenergy#83). The web shows a 500 from the login as "try later", never as
a two-factor request.

## Responses of the login

Handled by `app-login.login_proper()`:

| `success` | Extra fields | What the web does |
|---|---|---|
| `"true"` | `redirect`, `zona`, `idioma`, `uCcr` | Logged in. If `uCcr` is not empty it caches `{uCcr, email}` for 30 days as "remembered login" |
| `"userExpired"` with `userTfno` | `userTfno` (masked phone), `num`, `sol` | Opens the SMS dialog (`gotoExpiredUser(userTfno, num, sol)`) |
| `"userExpired"` without `userTfno` | `message` | Shows `message` in an alert. No SMS possible (for example, no phone on file) |
| `"googleNotExists"`, `"appleNotExists"` | | Social login only: go to sign-up |
| anything else | | "COMMON.LOGINERROR" (wrong credentials) |
| HTTP error | | 500: "COMMON.TRYLATER"; otherwise the error message |

Before the login the web may call `GET usuarioNew/comprobarActivacionCaptchaLogin/`
(`success: "si"` turns captcha on) and `GET usuarioNew/verificarLimiteIntentos/{user}/`
(`true` means a reCAPTCHA token is required for this user). The library calls
neither.

## The SMS dialog (`app-sms-dialog`)

Data it receives: `usuario`, `password`, `tel` (= `userTfno`), `num`, `sol`,
`remember`, `captchaResponse`, `codSolicitud`, plus social tokens.

1. **Send the code** (`enviarCodigo()`, buttons "Continue" and "Resend SMS"):
   the same login again, with the 12-value array and position 11 = `num` from
   the `userExpired` response.
   - Response with `userTfno`: the SMS was sent; the dialog shows the code form.
   - Response without `userTfno`: shows `message` and closes.
2. **Check the code** (`validarCodigoWS()`, button "Accept"):
   `POST usuarioNew/activarUsuarioCaducado/` with JSON body
   `{"usuario": "<username>", "codigo": "<6 digits>"}`.
   - `{"success": "true", "num": ...}`: the dialog closes returning `num`.
   - `{"success": "false", "numAccesos": "<n>"}`: wrong code. The web shows
     `3 - numAccesos` attempts left and disables the button at 0.
3. **Finish** (`expiredUserAfterCloseDialog(num)`): the login again with
   position 11 = the `num` returned by step 2. Expected `success: "true"`.

The code form requires exactly 6 digits. The dialog also offers changing the
phone (`usuarioNew/comprobarDatosPassword/`, `usuarioNew/cambiarTfno/` with
`sol`), out of scope here.

### Endpoints involved

| Step | Method and path (under the REST base) | Body |
|---|---|---|
| Login, send SMS, finish | `POST loginNew/login` | 12-value array |
| Check the code | `POST usuarioNew/activarUsuarioCaducado/` | `{"usuario", "codigo"}` |

Other SMS endpoints in the bundle (`activacionUsuario/reenviar/{x}/`,
`activacionUsuario/activarsms/{x}/{code}`, `registrarUsuarioNew/enviarEmailTercerSMS/{x}/`)
belong to sign-up activation, not to the login.

## Remembered login (`uCcr`)

**Read in the web code:** with "remember me" on, a successful login returns a
non-empty `uCcr`. The web keeps it 30 days (a client-side cache), replaces it
with the one each successful login returns, and drops it when a login returns
it empty. It logs in with password `"00000000"` and `uCcr` at position 7. If
such a login answers `userExpired`, the web opens the same SMS dialog, so the
token is not designed to skip two-factor authentication.

**Confirmed** (2026-12-11, 1 login about 1 h after the two-factor capture, with
a fresh cookie jar: only the anonymous cookies of `GET https://www.i-de.es`):

- The login with `"00000000"` and the `uCcr` from the capture's final login
  answered HTTP 200, `success: "true"`, and a keepalive afterwards reported a
  live session.
- It returned the **same** `uCcr` (140 characters): it does not rotate on
  every login.

**Not known:** its real lifetime on the server, whether a password change or a
logout revokes it, whether a token login counts for i-DE's login limits, and
whether it makes two-factor requests less frequent.

## Verification

The flow above was exercised end to end on 2026-12-11 with
`scripts/capture_2fa.py`; see the capture log below. Statements in the earlier
sections marked "Read in the web code" that the log confirms: the 12-value
payload, the `userExpired` response, the send step, the code check and the
final login. The `uCcr` login was verified separately (see "Remembered login").

## Capture log (2026-12-11, one account with two-factor pending)

Base `/consumidores/rest/`, library headers (iOS app), raw log kept locally in
`traces/twofa-capture-20261211/` (not committed).

1. **16:58 UTC, `login --payload legacy`** (the library's 10 values): HTTP 500,
   `Content-Type: text/plain;charset=ISO-8859-1`, body `server error`
   (12 bytes), `Connection: close`. It set a new `JSESSIONID`. All cookies
   (`JSESSIONID`, `NSC_*`, `_abck`, `bm_sz`, `GUEST_LANGUAGE_ID`) have path `/`,
   so they are shared by `/consumidores` and `/area-privada`. **Confirmed:** the
   library's login answers 500 for this account.
2. **`login --payload web`** (12 values, position 11 `null`): HTTP 200,
   `application/json;charset=utf-8`, **Confirmed:**

   ```json
   {"success": "userExpired",
    "message": "Usuario caducado por inactividad en el sistema",
    "userTfno": "******<3 digits>",
    "num": "<64 chars, base64-like, opaque>",
    "sol": "<68 chars, base64-like, opaque>"}
   ```

   All values are strings. It set a new `JSESSIONID`.
3. **`send`** (same login, position 11 = `num` from step 2): HTTP 200, the same
   shape as step 2: `success: "userExpired"`, same `message` and `userTfno`,
   **new** `num` and `sol`. New `JSESSIONID` again. In the web, a response with
   `userTfno` at this point means "SMS sent". Whether the first login (step 2)
   already sends an SMS is not known.

   Only **one SMS** arrived, so it was this step that sent it, not step 2.
4. **`verify <code>`** (`POST usuarioNew/activarUsuarioCaducado/` under
   `/consumidores/rest/`, body `{"usuario", "codigo"}`, cookies from step 3):
   HTTP 200, no new cookies. **Confirmed:**

   ```json
   {"success": "true", "numAccesos": "0", "num": "<68 chars, opaque>"}
   ```

   The wrong-code answer (`success: "false"`, `numAccesos`) was not exercised.
5. **`finish`** (login, position 11 = `num` from step 4): HTTP 200, the usual
   successful login, new `JSESSIONID`. **Confirmed:**

   ```json
   {"success": "true", "redirect": "<24 chars>", "zona": "B", "idioma": "ES",
    "uCcr": "<140 chars>"}
   ```

6. **`keepalive`**: HTTP 200, `{"total": "900", "usSes": "<non-empty>", "aviso": ...}`,
   so the session from step 5 is alive.

### Conclusions

- The library's 500 on login **is** the two-factor request: the short payload
  makes the server fail. With 12 values the same login answers `userExpired`.
- The whole flow works from the library's endpoints (`/consumidores/rest/`) and
  headers (iOS app); no captcha was asked.
- `num` changes at every step and is opaque. Each step needs the `num` of the
  previous response; the code check needs only username and code.
- The SMS is sent by the login that carries `num` (step 3), not by the first.

### Still open

1. Response to a wrong code, and what happens after 3 wrong codes.
2. Whether the session cookies are needed by the code check (it sends the
   username, so perhaps not).
3. How long the `num` from steps 3 and 4 stays valid (in this capture: about
   2 minutes between send and verify, seconds between verify and finish).
4. Whether a login with `uCcr` makes two-factor requests less frequent (it
   works and does not rotate: see "Remembered login").

## Library API (ideenergy)

Implemented as proposed here; see the CHANGELOG. The `uCcr` is exposed as
`Client.user_token` and accepted as `Client(..., user_token=...)`.

- The login always sends 12 values (position 11 `null`).
- `login()` raises `TwoFactorRequiredError(ClientError)` on `userExpired` with
  `userTfno`. It carries a frozen `TwoFactorChallenge(num, masked_phone)` (no
  personal data in `str()`). `userExpired` without `userTfno` keeps raising
  `UserExpiredError` with `message`.
- `request_two_factor_code(challenge) -> TwoFactorChallenge`: the login with
  `num`; returns the new challenge (new `num`). This is also "resend".
- `submit_two_factor_code(code) -> None`: `activarUsuarioCaducado`, then the
  login with the returned `num`. Raises `InvalidTwoFactorCodeError` with the
  attempts left on `success: "false"`. Leaves the client logged in.
