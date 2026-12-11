# Two-factor authentication (SMS) flow

Status labels as in `api.md`: **Confirmed** (checked against the API),
**Read in the web code** (taken from i-DE's own JavaScript, not yet exercised by
this library), **Suspected** (not verified).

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
non-empty `uCcr`. The web keeps it 30 days and logs in later with password
`"00000000"` and `uCcr` at position 7. **Not known** whether such a login skips
or resets the two-factor check, or whether it counts as a login for i-DE's rule.
The library already sends "remember me" and ignores `uCcr`.

## Still to confirm against the API

1. That the library's 10-value login answers HTTP 500 when two-factor is
   required, and the 12-value one answers `userExpired` (body, cookies).
2. Types of `num` and `sol` (string or number), and whether `num` changes
   between the first response, the send step and the check.
3. That `/consumidores/rest/usuarioNew/activarUsuarioCaducado/` exists, or
   whether the 2FA steps need `/area-privada/rest/`.
4. Whether the session cookies from step 1 are needed in steps 2 to 4.
5. Response of a wrong code and of the final login.

The capture procedure is `scripts/capture_2fa.py`; findings go into this file
and into `api.md` as they are confirmed.
