"""Tests for bounded blocking-work capacity configuration."""

from __future__ import annotations

import unittest

from anki_builder_app.concurrency.config import (
    BlockingWorkConfig,
    MutationWorkConfig,
    ProviderWorkConfig,
)


class BlockingWorkConfigTests(unittest.TestCase):
    def test_rejects_invalid_capacity(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_workers"):
            BlockingWorkConfig(max_workers=0, max_pending=1)
        with self.assertRaisesRegex(ValueError, "max_pending"):
            BlockingWorkConfig(max_workers=1, max_pending=-1)

    def test_rejects_invalid_fair_per_user_capacity(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_per_user"):
            ProviderWorkConfig(4, 8, 0, 1)
        with self.assertRaisesRegex(ValueError, "max_per_user"):
            ProviderWorkConfig(4, 8, 5, 1)
        with self.assertRaisesRegex(ValueError, "max_pending_per_user"):
            MutationWorkConfig(4, 8, 1, -1)


if __name__ == "__main__":
    unittest.main()
