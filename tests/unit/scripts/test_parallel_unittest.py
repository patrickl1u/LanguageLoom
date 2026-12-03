"""Parallel discovery must retain fixtures, failures, selection, and coverage."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.parallel_unittest import plan_shards


class ParallelUnittestTests(unittest.TestCase):
    def test_slow_module_is_balanced_by_cost_without_changing_any_assignment(self) -> None:
        modules = {"slow": ["one"], "fast_a": ["two"] * 10, "fast_b": ["three"] * 10}
        costs = {"default_seconds_per_test": 1, "modules": {"slow": 100}}
        shards = plan_shards(modules, 2, costs)
        self.assertEqual(shards, [["slow"], ["fast_a", "fast_b"]])
        self.assertEqual(sorted(module for shard in shards for module in shard), sorted(modules))

    def run_fixture(self, root: Path, *, failure: bool = False, crash: bool = False) -> tuple[subprocess.CompletedProcess, dict]:
        (root / "observed.py").write_text(
            "def choose(value):\n    if value:\n        return 1\n    return 2\n",
            encoding="utf-8",
        )
        for index in range(2):
            (root / f"test_worker_{index}.py").write_text(
                "import os\nimport unittest\nfrom pathlib import Path\nfrom observed import choose\n"
                f"marker = Path({str(root / f'fixture-{index}')!r})\n"
                "def setUpModule():\n"
                "    assert not marker.exists(), 'module fixture repeated'\n"
                "    marker.write_text('started')\n"
                "def tearDownModule(): marker.write_text('stopped')\n"
                "class Examples(unittest.TestCase):\n"
                "    @classmethod\n"
                "    def setUpClass(cls):\n"
                "        cls.values = []\n"
                "    def test_first(self):\n"
                f"        self.assertEqual(choose({bool(index)!r}), {1 if index else 2})\n"
                "        self.values.append('first')\n"
                "    def test_second(self):\n"
                "        self.assertEqual(self.values, ['first'])\n"
                + ("        self.fail('fixture regression')\n" if failure and index else "")
                + ("        os._exit(17)\n" if crash and index else "")
                + "class Skipped(unittest.TestCase):\n"
                "    @classmethod\n"
                "    def setUpClass(cls): raise unittest.SkipTest('fixture unavailable')\n"
                "    def test_never(self): raise AssertionError('must remain skipped')\n",
                encoding="utf-8",
            )
        config = root / "coverage.ini"
        config.write_text(f"[run]\nbranch = true\nsource = {root}\n", encoding="utf-8")
        environment = os.environ | {
            "PYTHONPATH": str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""),
            "COVERAGE_FILE": str(root / ".coverage"),
            "COVERAGE_RCFILE": str(config),
        }
        report = root / "timings.json"
        result = subprocess.run([
            sys.executable, "-m", "coverage", "run", "-m", "scripts.run_timed_unittest",
            "--workers", "2", "--timings-json", str(report),
            "discover", "-s", str(root), "-t", str(root),
        ], capture_output=True, text=True, env=environment, timeout=30, check=False)
        data = json.loads(report.read_text())
        if not failure and not crash:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            subprocess.run([
                sys.executable, "-m", "coverage", "combine", "--append",
            ], env=environment, check=True, capture_output=True, timeout=15)
            from coverage import CoverageData

            coverage_data = CoverageData(basename=str(root / ".coverage"))
            coverage_data.read()
            self.assertTrue(coverage_data.has_arcs())
            self.assertTrue({(2, 3), (2, 4)}.issubset(coverage_data.arcs(str(root / "observed.py"))))
        return result, data

    def test_complete_inventory_keeps_fixtures_class_skips_and_branch_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, report = self.run_fixture(root)
            self.assertTrue(report["successful"])
            self.assertTrue(report["inventory_matches"])
            self.assertEqual(report["workers"], 2)
            self.assertEqual(report["tests_run"], 4)
            self.assertEqual(report["skipped"], 2)
            self.assertEqual(len(report["collected_tests"]), 6)
            for index in range(2):
                self.assertEqual((root / f"fixture-{index}").read_text(), "stopped")

    def test_worker_failure_cannot_be_hidden_by_another_successful_worker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result, report = self.run_fixture(Path(directory), failure=True)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(report["successful"])
            self.assertTrue(report["inventory_matches"])
            self.assertEqual(report["failures"], 1)
            self.assertEqual(report["tests_run"], 4)

    def test_crashed_worker_without_a_report_fails_inventory_verification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result, report = self.run_fixture(Path(directory), crash=True)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(report["successful"])
            self.assertFalse(report["inventory_matches"])
            self.assertEqual(report["tests_run"], 2)
