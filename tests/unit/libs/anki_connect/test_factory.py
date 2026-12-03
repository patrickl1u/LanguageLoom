"""Tests for Anki client factory selection."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.libs.anki_connect import (
    AnkiClientFactory,
    AnkiClientFactoryBuilder,
    AnkiConnectClient,
    AnkiConnectSettings,
    FakeAnkiConnectClient,
)


class AnkiClientFactoryTests(unittest.TestCase):
    """Verify dry-run and prod client selection."""

    def test_factory_returns_fake_client_in_dry_run(self) -> None:
        client = AnkiClientFactory(
            AnkiConnectSettings("http://example.invalid", 60),
            Mock(),
            dry_run=True,
        ).create()

        self.assertIsInstance(client, FakeAnkiConnectClient)

    def test_factory_returns_real_client_in_prod(self) -> None:
        http_client = Mock()
        settings = AnkiConnectSettings("http://example.invalid", 30)
        client = AnkiClientFactory(settings, http_client, dry_run=False).create()

        self.assertIsInstance(client, AnkiConnectClient)
        self.assertIs(client.settings, settings)
        self.assertIs(client.http_client, http_client)

    def test_builder_binds_policy_to_endpoint_factories(self) -> None:
        http_client = Mock()
        builder = AnkiClientFactoryBuilder(17.5, http_client, dry_run=False)

        factory = builder.for_url("http://anki.example:8765")

        self.assertEqual(factory.settings.url, "http://anki.example:8765")
        self.assertEqual(factory.settings.timeout_seconds, 17.5)
        self.assertIs(factory.http_client, http_client)
        self.assertFalse(factory.dry_run)


if __name__ == "__main__":
    unittest.main()
