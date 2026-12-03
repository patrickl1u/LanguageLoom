"""Tests for image map repository and formatting behavior."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from anki_builder_app.content.images import (
    JsonImageMapRepository,
    NullImageMapRepository,
    build_image_field,
    load_image_map,
)


class ImageLibraryTests(unittest.TestCase):
    """Verify image map behavior remains optional and deterministic."""

    def test_missing_image_map_loads_empty(self) -> None:
        missing = Path(tempfile.gettempdir()) / "missing-image-map-for-tests.json"

        self.assertEqual(load_image_map(missing), {})

    def test_null_repository_returns_empty_lookup(self) -> None:
        result = NullImageMapRepository().lookup("å‹™å¯¦", Path("media"))

        self.assertEqual(result.field, "")
        self.assertEqual(result.path, "")

    def test_json_repository_loads_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "image_map.json"
            path.write_text(json.dumps({"å‹™å¯¦": "images/wushi.png"}), encoding="utf-8")

            repository = JsonImageMapRepository(path)

            self.assertEqual(repository.load(), {"å‹™å¯¦": "images/wushi.png"})

    def test_build_image_field_uses_basename_and_media_dir(self) -> None:
        result = build_image_field("å‹™å¯¦", {"å‹™å¯¦": "images/wushi.png"}, Path("media"))

        self.assertEqual(result.field, '<img src="wushi.png">')
        self.assertEqual(result.path, str(Path("media") / "wushi.png"))


if __name__ == "__main__":
    unittest.main()

