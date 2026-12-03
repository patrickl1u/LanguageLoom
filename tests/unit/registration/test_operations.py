"""Tests for registration runtime operation construction."""

from __future__ import annotations

import unittest

from anki_builder_app.registration.operations import registration_operation


class RegistrationOperationTests(unittest.TestCase):
    def test_uses_stable_runtime_identity(self) -> None:
        operation = registration_operation(
            instance_id="registration-1",
            app_user_id=70,
            actor_user_id=7,
            operation_name="registration_finish",
        )

        self.assertEqual(operation.runtime_id, "registration:registration-1")
        self.assertEqual(operation.app_user_id, 70)
        self.assertEqual(operation.actor_user_id, 7)
        self.assertFalse(operation.unload_on_close)


if __name__ == "__main__":
    unittest.main()
