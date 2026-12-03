"""Tests for JSON image-map repository behavior."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from anki_builder_app.content.images.image_map import (
    JsonImageMapRepository,
    NullImageMapRepository,
    build_image_field,
)


class ImageMapRepositoryTests(unittest.TestCase):
    def test_null_repository_returns_empty_lookup(self) -> None:
        lookup = NullImageMapRepository().lookup("term", Path("/media"))

        self.assertEqual(lookup.field, "")
        self.assertEqual(lookup.path, "")

    def test_json_repository_caches_loaded_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "images.json"
            path.write_text(json.dumps({"認同": "first.png"}), encoding="utf-8")
            repository = JsonImageMapRepository(path)

            self.assertEqual(repository.load(), {"認同": "first.png"})
            path.write_text(json.dumps({"認同": "second.png"}), encoding="utf-8")

            self.assertEqual(repository.load(), {"認同": "first.png"})

    def test_build_image_field_uses_basename_and_escapes_html(self) -> None:
        lookup = build_image_field("term", {"term": "../bad/<x>.png"}, Path("/media"))

        self.assertEqual(lookup.field, '<img src="&lt;x&gt;.png">')
        self.assertEqual(lookup.path, "/media/<x>.png")


if __name__ == "__main__":
    unittest.main()
