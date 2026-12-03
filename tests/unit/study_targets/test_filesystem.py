"""Tests for filesystem-backed study-target runtime cleanup."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.configuration.paths import RuntimePathConfig
from anki_builder_app.study_targets.filesystem import (
    FilesystemStudyTargetRuntimeCleanup,
)


class FilesystemStudyTargetRuntimeCleanupTests(unittest.TestCase):
    """Remove only disposable state contained by the profile runtime root."""

    def test_remove_target_removes_a_contained_runtime_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = _runtime_paths(Path(temp_dir))
            target_dir = paths.profile_runtime_dir("safe-target")
            target_dir.mkdir(parents=True)
            (target_dir / "cache.json").write_text("{}", encoding="utf-8")

            FilesystemStudyTargetRuntimeCleanup(paths).remove_target(
                "safe-target"
            )

            self.assertFalse(target_dir.exists())

    def test_remove_target_is_a_no_op_when_runtime_state_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = _runtime_paths(Path(temp_dir))
            target_dir = paths.profile_runtime_dir("missing-target")

            FilesystemStudyTargetRuntimeCleanup(paths).remove_target(
                "missing-target"
            )

            self.assertFalse(target_dir.exists())

    def test_remove_target_retains_a_symlink_resolving_outside_the_root(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            paths = _runtime_paths(root)
            profiles_root = paths.runtime_root / "profiles"
            profiles_root.mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            sentinel = outside / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            escaped_link = paths.profile_runtime_dir("escaped")
            escaped_link.symlink_to(outside, target_is_directory=True)

            FilesystemStudyTargetRuntimeCleanup(paths).remove_target("escaped")

            self.assertTrue(escaped_link.is_symlink())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_remove_target_suppresses_filesystem_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = _runtime_paths(Path(temp_dir))
            target_dir = paths.profile_runtime_dir("locked-target")
            target_dir.mkdir(parents=True)
            cleaner = FilesystemStudyTargetRuntimeCleanup(paths)

            with patch(
                "anki_builder_app.study_targets.filesystem.shutil.rmtree",
                side_effect=OSError("permission denied"),
            ):
                cleaner.remove_target("locked-target")

            self.assertTrue(target_dir.exists())


def _runtime_paths(root: Path) -> RuntimePathConfig:
    return RuntimePathConfig(
        workspace_root=root,
        data_dir=root / "data",
        runtime_root=root / "runtime",
        media_dir=root / "runtime" / "media",
        default_image_map_json=root / "data" / "image_map.json",
    )


if __name__ == "__main__":
    unittest.main()
