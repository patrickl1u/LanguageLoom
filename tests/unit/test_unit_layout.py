"""Tests that keep unit-test paths aligned with production module paths."""

from __future__ import annotations

from pathlib import Path
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
UNIT_ROOT = REPO_ROOT / "tests" / "unit"
APP_ROOT = REPO_ROOT / "anki_builder_app"
SCRIPTS_ROOT = REPO_ROOT / "scripts"


class UnitTestLayoutTests(unittest.TestCase):
    """Guard the mirrored unit-test layout."""

    def test_unit_test_directories_are_discoverable_packages(self) -> None:
        missing_markers: set[str] = set()
        for test_file in sorted(UNIT_ROOT.rglob("test_*.py")):
            directory = test_file.parent
            while directory != UNIT_ROOT:
                if not (directory / "__init__.py").is_file():
                    missing_markers.add(str(directory.relative_to(UNIT_ROOT)))
                directory = directory.parent

        self.assertEqual(sorted(missing_markers), [])

    def test_unit_tests_mirror_production_modules(self) -> None:
        missing_targets: list[str] = []
        for test_file in sorted(UNIT_ROOT.rglob("test*.py")):
            if test_file.name == "test_unit_layout.py":
                continue
            target = _production_target_for(test_file)
            if not target.exists():
                missing_targets.append(
                    f"{test_file.relative_to(UNIT_ROOT)} -> {target.relative_to(REPO_ROOT)}"
                )

        self.assertEqual(missing_targets, [])

    def test_removed_legacy_unit_layout_directories_stay_empty(self) -> None:
        stale_paths = [
            UNIT_ROOT / "app",
            UNIT_ROOT / "interfaces" / "discord" / "command_handlers",
        ]
        populated = [
            str(path.relative_to(UNIT_ROOT))
            for path in stale_paths
            if path.exists() and any(child.name != "__pycache__" for child in path.iterdir())
        ]

        self.assertEqual(populated, [])

def _production_target_for(test_file: Path) -> Path:
    relative = test_file.relative_to(UNIT_ROOT)
    module_name = _module_name_from_test_file(test_file)
    if relative.parts[0] == "scripts":
        target = SCRIPTS_ROOT / relative.parent.relative_to("scripts") / module_name
        if target.exists():
            return target
        # Script owners may be shell entry points. Keep their Python tests in
        # the same mirrored directory without pretending the shell is Python.
        return target.with_suffix(".sh")
    if relative.parts[0] == "tools":
        return APP_ROOT / "tools" / relative.parent.relative_to("tools") / module_name
    return APP_ROOT / relative.parent / module_name


def _module_name_from_test_file(test_file: Path) -> str:
    if not test_file.name.startswith("test_"):
        raise AssertionError(f"unit test file must use test_<module>.py: {test_file}")
    return f"{test_file.name[5:-3]}.py"


if __name__ == "__main__":
    unittest.main()
