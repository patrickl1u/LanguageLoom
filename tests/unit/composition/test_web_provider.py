"""Tests for web application dependency composition."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.composition.web_provider import WebProvider
from anki_builder_app.registration.config import (
    RegistrationConfig,
    RegistrationInstanceConfig,
)
from tests.helpers.canonical_users import canonical_user_adapters


class WebProviderTests(unittest.TestCase):
    def test_registration_adapter_is_explicitly_seeded_at_composition(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).database
            config = RegistrationConfig(
                instances=(
                    RegistrationInstanceConfig(
                        id="registration-1",
                        anki_connect_url="http://registration.example:8765",
                        vnc_host="registration-vnc",
                        vnc_port=5900,
                    ),
                ),
                session_ttl_seconds=300,
                vnc_connect_timeout_seconds=10.0,
            )

            repository = WebProvider().registration_repository(config, database)

            instances = repository.list_instances()

        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0].id, "registration-1")
        self.assertEqual(instances[0].lifecycle_status, "cleanup_required")


if __name__ == "__main__":
    unittest.main()
