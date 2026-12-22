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

"""Two-factor (SMS) login.

Fixtures have the shape captured on 2026-12-11 (docs/2fa-flow.md) with made-up
values. two-factor-check-failed comes from the i-DE web code, not a capture.
"""

import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ideenergy import (
    Client,
    InvalidTwoFactorCodeError,
    TwoFactorChallenge,
    TwoFactorRequiredError,
    UserExpiredError,
)
from ideenergy.cli import complete_two_factor
from ideenergy.endpoints import _LOGIN_ENDPOINT, _TWO_FACTOR_CHECK_ENDPOINT
from ideenergy.spec import find_spec, validate

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.bin").read_bytes()


def fixture_json(name: str) -> dict:
    return json.loads(fixture(name))


# The login does GET <site> first; its answer is ignored
SITE = b""


def posts(mock: AsyncMock) -> list[tuple[str, object]]:
    return [
        (c.args[1], c.kwargs.get("json"))
        for c in mock.await_args_list
        if c.args[0] == "POST"
    ]


class TestClientTwoFactor(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Client(None, "user", "secret")

    def patch_requests(self, *answers: bytes):
        return patch(
            "ideenergy.Client.request_bytes",
            new_callable=AsyncMock,
            side_effect=list(answers),
        )

    async def test_login_sends_the_12_values_of_the_web(self):
        with self.patch_requests(SITE, fixture("login-ok")) as rb:
            await self.client.login()

        [(url, payload)] = posts(rb)
        self.assertEqual(url, _LOGIN_ENDPOINT)
        self.assertEqual(len(payload), 12)
        self.assertEqual(payload[:2], ["user", "secret"])
        self.assertIsNone(payload[11])
        self.assertTrue(self.client.is_logged)

    async def test_login_raises_two_factor_required_with_the_challenge(self):
        with (
            self.patch_requests(SITE, fixture("login-two-factor")),
            self.assertRaises(TwoFactorRequiredError) as ctx,
        ):
            await self.client.login()

        data = fixture_json("login-two-factor")
        self.assertEqual(
            ctx.exception.challenge,
            TwoFactorChallenge(num=data["num"], masked_phone="******123"),
        )
        self.assertFalse(self.client.is_logged)

    async def test_two_factor_required_is_a_user_expired_error(self):
        # Callers that handle UserExpiredError keep working
        with (
            self.patch_requests(SITE, fixture("login-two-factor")),
            self.assertRaises(UserExpiredError),
        ):
            await self.client.login()

    async def test_user_expired_without_phone_is_not_two_factor(self):
        with (
            self.patch_requests(SITE, fixture("login-user-expired")),
            self.assertRaises(UserExpiredError) as ctx,
        ):
            await self.client.login()

        self.assertNotIsInstance(ctx.exception, TwoFactorRequiredError)

    async def test_request_code_sends_the_num_and_returns_a_new_challenge(self):
        old = TwoFactorChallenge(num="old-num", masked_phone="******123")
        with self.patch_requests(SITE, fixture("login-two-factor")) as rb:
            new = await self.client.request_two_factor_code(old)

        [(url, payload)] = posts(rb)
        self.assertEqual(url, _LOGIN_ENDPOINT)
        self.assertEqual(payload[11], "old-num")
        self.assertEqual(new.num, fixture_json("login-two-factor")["num"])
        self.assertFalse(self.client.is_logged)

    async def test_request_code_without_challenge_in_answer_fails(self):
        old = TwoFactorChallenge(num="old-num", masked_phone="******123")
        with (
            self.patch_requests(SITE, fixture("login-user-expired")),
            self.assertRaises(UserExpiredError),
        ):
            await self.client.request_two_factor_code(old)

    async def test_submit_code_checks_it_and_logs_in_with_the_new_num(self):
        with self.patch_requests(
            fixture("two-factor-check-ok"), SITE, fixture("login-ok")
        ) as rb:
            await self.client.submit_two_factor_code(" 123456 ")

        (check_url, check_body), (login_url, payload) = posts(rb)
        self.assertEqual(check_url, _TWO_FACTOR_CHECK_ENDPOINT)
        self.assertEqual(check_body, {"usuario": "user", "codigo": "123456"})
        self.assertEqual(login_url, _LOGIN_ENDPOINT)
        self.assertEqual(payload[11], fixture_json("two-factor-check-ok")["num"])
        self.assertTrue(self.client.is_logged)

    async def test_wrong_code_raises_with_attempts_left_and_stops(self):
        with (
            self.patch_requests(fixture("two-factor-check-failed")) as rb,
            self.assertRaises(InvalidTwoFactorCodeError) as ctx,
        ):
            await self.client.submit_two_factor_code("654321")

        self.assertEqual(rb.await_count, 1)
        self.assertEqual(ctx.exception.attempts_left, 2)
        self.assertFalse(self.client.is_logged)

    async def test_malformed_code_sends_nothing(self):
        for code in ("12345", "1234567", "12a456", ""):
            with self.subTest(code=code), self.patch_requests() as rb:
                with self.assertRaises(ValueError):
                    await self.client.submit_two_factor_code(code)
                rb.assert_not_awaited()

    def test_messages_hold_no_secrets(self):
        data = fixture_json("login-two-factor")
        challenge = TwoFactorChallenge(num=data["num"], masked_phone="******123")
        err = TwoFactorRequiredError(data, challenge)
        for text in (str(err), repr(challenge)):
            self.assertNotIn(data["num"], text)


class TestAttemptsLeft(unittest.TestCase):
    def test_as_the_web_computes_it(self):
        cases = {"1": 2, "2": 1, "3": 0, "0": 0, "x": None}
        for used, left in cases.items():
            with self.subTest(used=used):
                err = InvalidTwoFactorCodeError({"numAccesos": used})
                self.assertEqual(err.attempts_left, left)

    def test_missing(self):
        self.assertIsNone(InvalidTwoFactorCodeError({}).attempts_left)


class TestSpec(unittest.TestCase):
    def test_recorded_responses_match_the_spec(self):
        cases = [
            ("login-two-factor", _LOGIN_ENDPOINT),
            ("login-user-expired", _LOGIN_ENDPOINT),
            ("two-factor-check-ok", _TWO_FACTOR_CHECK_ENDPOINT),
            ("two-factor-check-failed", _TWO_FACTOR_CHECK_ENDPOINT),
        ]
        for name, url in cases:
            with self.subTest(name):
                spec = find_spec("POST", url)
                self.assertIsNotNone(spec)
                self.assertEqual(validate(fixture_json(name), spec.response), [])


class TestCliTwoFactor(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.challenge = TwoFactorChallenge(num="n0", masked_phone="******123")
        self.client = AsyncMock(spec=Client)
        self.client.request_two_factor_code.side_effect = lambda c: TwoFactorChallenge(
            num=c.num + "+", masked_phone=c.masked_phone
        )
        self.output: list[str] = []

    async def run_dialog(self, *answers: str) -> bool:
        replies = iter(answers)
        return await complete_two_factor(
            self.client,
            self.challenge,
            prompt=lambda _: next(replies),
            out=self.output.append,
        )

    async def test_declining_sends_nothing(self):
        self.assertFalse(await self.run_dialog("n"))
        self.client.request_two_factor_code.assert_not_awaited()
        self.client.submit_two_factor_code.assert_not_awaited()

    async def test_sends_the_sms_and_submits_the_code(self):
        self.assertTrue(await self.run_dialog("y", "123456"))
        self.client.request_two_factor_code.assert_awaited_once_with(self.challenge)
        self.client.submit_two_factor_code.assert_awaited_once_with("123456")
        self.assertIn("******123", self.output[0])

    async def test_empty_answer_resends_with_the_latest_challenge(self):
        self.assertTrue(await self.run_dialog("y", "", "123456"))
        calls = self.client.request_two_factor_code.await_args_list
        self.assertEqual([c.args[0].num for c in calls], ["n0", "n0+"])

    async def test_wrong_code_lets_the_user_try_again(self):
        self.client.submit_two_factor_code.side_effect = [
            InvalidTwoFactorCodeError({"success": "false", "numAccesos": "1"}),
            None,
        ]
        self.assertTrue(await self.run_dialog("y", "111111", "123456"))
        self.assertIn("Wrong code (2 attempts left).", self.output)

    async def test_stops_when_no_attempts_are_left(self):
        self.client.submit_two_factor_code.side_effect = InvalidTwoFactorCodeError(
            {"success": "false", "numAccesos": "3"}
        )
        self.assertFalse(await self.run_dialog("y", "111111"))
        self.client.submit_two_factor_code.assert_awaited_once()

    async def test_malformed_code_is_asked_again(self):
        self.client.submit_two_factor_code.side_effect = [
            ValueError("The two-factor code must be 6 digits"),
            None,
        ]
        self.assertTrue(await self.run_dialog("y", "12", "123456"))

    async def test_quit(self):
        self.assertFalse(await self.run_dialog("y", "q"))
        self.client.submit_two_factor_code.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
