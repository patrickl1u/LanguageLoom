"""Tests for shared web response builders."""

from __future__ import annotations

import unittest

from anki_builder_app.interfaces.web.responses import redirect


class ResponseTests(unittest.TestCase):
    def test_redirect_encodes_messages_and_preserves_existing_query(self) -> None:
        response = redirect(
            "/profiles?tab=all",
            message="saved & ready",
            error="bad",
        )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            response.headers["location"],
            "/profiles?tab=all&message=saved+%26+ready&error=bad",
        )

    def test_redirect_without_messages_keeps_path_unchanged(self) -> None:
        response = redirect("/profiles")

        self.assertEqual(response.headers["location"], "/profiles")


if __name__ == "__main__":
    unittest.main()
