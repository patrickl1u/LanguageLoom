"""Tests for safe administration error response mapping."""

from __future__ import annotations

import unittest

from anki_builder_app.administration.errors import AdministrationConflictError
from anki_builder_app.interfaces.web.admin.responses import (
    administration_error_redirect,
)


class AdministrationResponseTests(unittest.TestCase):
    def test_expected_error_is_redirected_without_internal_details(self) -> None:
        response = administration_error_redirect(
            "/admin/users",
            AdministrationConflictError("safe conflict"),
            prefix="Update failed",
        )

        self.assertEqual(response.status_code, 303)
        self.assertIn("Update+failed%3A+safe+conflict", response.headers["location"])


if __name__ == "__main__":
    unittest.main()
