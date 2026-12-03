"""Tests for configured zhwiki definition synthesis paths."""

from __future__ import annotations

import unittest
from pathlib import Path

from scripts import synthesize_definition_from_zhwiki


class SynthesizeDefinitionFromZhwikiTests(unittest.TestCase):
    def test_parse_args_uses_explicit_configured_index_path(self) -> None:
        args = synthesize_definition_from_zhwiki.parse_args(
            Path("/configured/zhwiki.sqlite3"),
            [],
        )

        self.assertEqual(args.zhwiki_index, "/configured/zhwiki.sqlite3")


if __name__ == "__main__":
    unittest.main()
