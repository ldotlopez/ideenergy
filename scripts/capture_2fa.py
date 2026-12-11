"""Capture i-DE's two-factor (SMS) login flow, one request per step.

Each step sends exactly one request (two for a login: the base URL GET, as the
library does), never retries, and appends the full exchange to
<dir>/exchanges.jsonl. Cookies and the 2FA state are kept in <dir> between
steps, so each step is a separate run and nothing is lost if one fails.

The log keeps headers, cookies and bodies as received, with the password and the
SMS code masked. It stays on this machine (the directory is git-ignored): redact
it before copying anything into docs or issues.

Steps, see docs/2fa-flow.md:

    login --payload legacy   the library's 10-value login (expected: HTTP 500?)
    login --payload web      the web's 12-value login (expected: userExpired)
    login --payload token    remembered login with the saved uCcr
    send                     login with num: asks i-DE to send the SMS
    verify CODE              usuarioNew/activarUsuarioCaducado/
    finish                   login with the num returned by verify
    keepalive                loginNew/mantenerSesion/, to check the session
    show                     print the saved state

Credentials come from I_DE_ENERGY_USERNAME and I_DE_ENERGY_PASSWORD (.env).
"""

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import dotenv
import yarl

from ideenergy.client import Client

BASES = {
    "consumidores": "https://www.i-de.es/consumidores/rest",
    "area-privada": "https://www.i-de.es/area-privada/rest",
}
SITE_URL = "https://www.i-de.es"
SYS_INFO = ["Android 6.0", "Móvil", "Chrome 119.0.0.0"]


@dataclass(frozen=True, slots=True)
class Credentials:
    username: str
    password: str


class Capture:
    def __init__(self, directory: Path, base: str, creds: Credentials) -> None:
        self.directory = directory
        self.base = BASES[base]
        self.creds = creds
        self.log_path = directory / "exchanges.jsonl"
        self.state_path = directory / "state.json"
        self.cookies_path = directory / "cookies.pickle"
        self.masked: list[str] = [creds.password]
        self.unsafe_cookies = False
        directory.mkdir(parents=True, exist_ok=True)

    # State and logging

    def load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {}
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def update_state(self, **values: Any) -> None:
        state = self.load_state() | values
        self.state_path.write_text(
            json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def mask(self, text: str) -> str:
        for secret in filter(None, self.masked):
            text = text.replace(secret, "<masked>")
        return text

    def log(self, record: dict[str, Any]) -> None:
        record = {"ts": datetime.now(UTC).isoformat(), **record}
        line = self.mask(json.dumps(record, ensure_ascii=False))
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    # HTTP

    async def request(
        self,
        session: aiohttp.ClientSession,
        step: str,
        method: str,
        url: str,
        json_body: Any = None,
    ) -> tuple[int, Any]:
        headers = dict(Client._HEADERS)
        record: dict[str, Any] = {
            "step": step,
            "method": method,
            "url": url,
            "request_headers": headers,
            "request_body": json_body,
            "request_cookies": {
                c.key: c.value
                for c in session.cookie_jar.filter_cookies(yarl.URL(url)).values()
            },
        }
        try:
            async with session.request(
                method, url, json=json_body, headers=headers, allow_redirects=True
            ) as resp:
                raw = await resp.read()
                record |= {
                    "status": resp.status,
                    "final_url": str(resp.url),
                    "history": [(r.status, str(r.url)) for r in resp.history],
                    "response_headers": list(resp.headers.items()),
                    "set_cookies": [
                        {"key": m.key, "value": m.value, **dict(m.items())}
                        for m in resp.cookies.values()
                    ],
                }
                text = raw.decode("utf-8", errors="replace")
                try:
                    body: Any = json.loads(text)
                    record["response_json"] = body
                except ValueError:
                    body = None
                    record["response_text"] = text[:20000]
                status = resp.status
        except aiohttp.ClientError as exc:
            record["error"] = repr(exc)
            self.log(record)
            raise
        self.log(record)
        return status, body

    async def run(self, step: str, func) -> None:
        jar = aiohttp.CookieJar(unsafe=self.unsafe_cookies)
        if self.cookies_path.exists():
            jar.load(self.cookies_path)
        async with aiohttp.ClientSession(cookie_jar=jar) as session:
            try:
                await func(session)
            finally:
                jar.save(self.cookies_path)
                self.log(
                    {
                        "step": step,
                        "cookie_jar": [
                            {"key": c.key, "domain": c["domain"], "path": c["path"]}
                            for c in jar
                        ],
                    }
                )

    # Steps

    def payload(self, kind: str, num: Any = None) -> list[Any]:
        u, p = self.creds.username, self.creds.password
        if kind == "legacy":
            return [u, p, "", *SYS_INFO, "0", "", "s", ""]
        if kind == "token":
            # Remembered login, as the web does it: password "00000000", uCcr
            return [
                u,
                "00000000",
                None,
                *SYS_INFO,
                "0",
                self.load_state()["uCcr"],
                "s",
                None,
                None,
                num,
            ]
        return [u, p, None, *SYS_INFO, "0", "", "s", None, None, num]

    async def login(
        self, session: aiohttp.ClientSession, step: str, kind: str, num: Any = None
    ) -> Any:
        await self.request(session, step, "GET", SITE_URL)
        status, body = await self.request(
            session,
            step,
            "POST",
            f"{self.base}/loginNew/login",
            self.payload(kind, num),
        )
        summarize(step, status, body)
        if isinstance(body, dict) and body.get("uCcr"):
            previous = self.load_state().get("uCcr")
            changed = None if previous is None else body["uCcr"] != previous
            print(f"{step}: uCcr received, changed from the saved one: {changed}")
            self.update_state(uCcr=body["uCcr"], **{f"{step}_uCcr_changed": changed})
        if isinstance(body, dict):
            found = {k: body[k] for k in ("num", "sol", "userTfno") if k in body}
            if found:
                self.update_state(**{f"{step}_{k}": v for k, v in found.items()})
                if "num" in found:
                    self.update_state(num=found["num"])
        return body

    async def verify(self, session: aiohttp.ClientSession, code: str) -> None:
        self.masked.append(code)
        body = {"usuario": self.creds.username, "codigo": code}
        status, resp = await self.request(
            session,
            "verify",
            "POST",
            f"{self.base}/usuarioNew/activarUsuarioCaducado/",
            body,
        )
        summarize("verify", status, resp)
        if isinstance(resp, dict) and "num" in resp:
            self.update_state(verify_num=resp["num"], num=resp["num"])

    async def keepalive(self, session: aiohttp.ClientSession) -> None:
        status, body = await self.request(
            session, "keepalive", "POST", f"{self.base}/loginNew/mantenerSesion/"
        )
        summarize("keepalive", status, body)


def summarize(step: str, status: int, body: Any) -> None:
    shape = (
        {k: type(v).__name__ for k, v in body.items()}
        if isinstance(body, dict)
        else type(body).__name__
    )
    success = body.get("success") if isinstance(body, dict) else None
    print(f"{step}: HTTP {status}, success={success!r}, fields={shape}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dir", type=Path, default=Path("traces/twofa-capture"))
    parser.add_argument("--base", choices=sorted(BASES), default="consumidores")
    sub = parser.add_subparsers(dest="step", required=True)
    login = sub.add_parser("login")
    login.add_argument("--payload", choices=["legacy", "web", "token"], required=True)
    sub.add_parser("send")
    verify = sub.add_parser("verify")
    verify.add_argument("code")
    sub.add_parser("finish")
    sub.add_parser("keepalive")
    sub.add_parser("show")
    return parser


def main() -> int:
    dotenv.load_dotenv(dotenv.find_dotenv(usecwd=True))
    args = build_parser().parse_args()
    creds = Credentials(
        os.environ["I_DE_ENERGY_USERNAME"], os.environ["I_DE_ENERGY_PASSWORD"]
    )
    cap = Capture(args.dir, args.base, creds)
    state = cap.load_state()

    match args.step:
        case "show":
            print(json.dumps(state, indent=2, ensure_ascii=False))
            return 0
        case "login":
            step = f"login_{args.payload}"
            func = lambda s: cap.login(s, step, args.payload)
        case "send":
            if "num" not in state:
                sys.exit("No num saved: run 'login --payload web' first")
            step = "send"
            func = lambda s: cap.login(s, step, "web", state["num"])
        case "verify":
            if not (args.code.isdigit() and len(args.code) == 6):
                sys.exit("The code must be 6 digits")
            step = "verify"
            func = lambda s: cap.verify(s, args.code)
        case "finish":
            if "verify_num" not in state:
                sys.exit("No num from verify: run 'verify CODE' first")
            step = "finish"
            func = lambda s: cap.login(s, step, "web", state["verify_num"])
        case "keepalive":
            step = "keepalive"
            func = cap.keepalive
    asyncio.run(cap.run(step, func))
    print(f"Logged to {cap.log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
