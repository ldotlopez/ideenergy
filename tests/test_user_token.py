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

"""User token (uCcr): the "remember me" token that replaces the password.

Confirmed on 2026-12-11: a login with password "00000000" and the token at
position 7 succeeds and returns the same token (docs/2fa-flow.md).
"""

import json
import unittest
from unittest.mock import AsyncMock, patch

from ideenergy import Client, MockClient
from ideenergy.endpoints import _LOGIN_ENDPOINT

TOKEN = "T" * 140
SITE = b""


def login_ok(token: str) -> bytes:
    return json.dumps(
        {
            "redirect": "informacion-del-contrato",
            "zona": "B",
            "success": "true",
            "idioma": "ES",
            "uCcr": token,
        }
    ).encode()


def login_payloads(mock: AsyncMock) -> list[list]:
    return [
        c.kwargs["json"]
        for c in mock.await_args_list
        if c.args[:2] == ("POST", _LOGIN_ENDPOINT)
    ]


class TestUserToken(unittest.IsolatedAsyncioTestCase):
    async def login(self, client: Client, answer: bytes) -> list:
        with patch(
            "ideenergy.Client.request_bytes",
            new_callable=AsyncMock,
            side_effect=[SITE, answer],
        ) as rb:
            await client.login()
        [payload] = login_payloads(rb)
        return payload

    def test_needs_a_password_or_a_token(self):
        with self.assertRaises(ValueError):
            Client(None, "user")
        with self.assertRaises(ValueError):
            Client(None, "user", "", user_token="")

        Client(None, "user", user_token=TOKEN)
        Client(None, "user", "secret")
        MockClient(None, "user", user_token=TOKEN)

    async def test_password_login_sends_no_token(self):
        payload = await self.login(Client(None, "user", "secret"), login_ok(""))
        self.assertEqual(payload[1], "secret")
        self.assertEqual(payload[7], "")

    async def test_token_login_replaces_the_password(self):
        client = Client(None, "user", "secret", user_token=TOKEN)
        payload = await self.login(client, login_ok(TOKEN))

        self.assertEqual(payload[1], "00000000")
        self.assertEqual(payload[7], TOKEN)
        self.assertNotIn("secret", payload)
        self.assertTrue(client.is_logged)

    async def test_password_login_exposes_the_token_it_gets(self):
        client = Client(None, "user", "secret")
        self.assertIsNone(client.user_token)

        await self.login(client, login_ok(TOKEN))

        self.assertEqual(client.user_token, TOKEN)

    async def test_a_new_token_replaces_the_old_one(self):
        client = Client(None, "user", user_token="old")
        await self.login(client, login_ok(TOKEN))
        self.assertEqual(client.user_token, TOKEN)

    async def test_an_empty_token_keeps_the_current_one(self):
        client = Client(None, "user", user_token=TOKEN)
        await self.login(client, login_ok(""))
        self.assertEqual(client.user_token, TOKEN)

    async def test_two_factor_login_with_token_keeps_using_it(self):
        client = Client(None, "user", user_token=TOKEN)
        check = json.dumps({"success": "true", "numAccesos": "0", "num": "n1"})
        with patch(
            "ideenergy.Client.request_bytes",
            new_callable=AsyncMock,
            side_effect=[check.encode(), SITE, login_ok(TOKEN)],
        ) as rb:
            await client.submit_two_factor_code("123456")

        [payload] = login_payloads(rb)
        self.assertEqual(
            (payload[1], payload[7], payload[11]), ("00000000", TOKEN, "n1")
        )

    def test_token_is_not_in_str_or_repr(self):
        client = Client(None, "user", user_token=TOKEN)
        self.assertNotIn(TOKEN, str(client))
        self.assertNotIn(TOKEN, repr(client))


if __name__ == "__main__":
    unittest.main()
