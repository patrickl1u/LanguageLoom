"""Tests for registration VNC cookie encoding."""

from __future__ import annotations

import unittest

from anki_builder_app.registration.cookies import decode_vnc_cookie, encode_vnc_cookie


class RegistrationCookieTests(unittest.TestCase):
    def test_session_and_token_round_trip(self) -> None:
        encoded = encode_vnc_cookie("registration-session", "private-token")

        self.assertEqual(
            decode_vnc_cookie(encoded),
            ("registration-session", "private-token"),
        )

    def test_malformed_cookie_is_rejected(self) -> None:
        malformed_values = (
            "",
            "missing-separator",
            ".",
            ".private-token",
            "registration-session.",
            " .private-token",
            "registration-session. ",
        )

        for value in malformed_values:
            with self.subTest(value=value):
                self.assertIsNone(decode_vnc_cookie(value))


if __name__ == "__main__":
    unittest.main()
