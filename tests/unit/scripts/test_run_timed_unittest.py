from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import run_timed_unittest as subject


class TimedUnittestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(setattr, sys, "path", sys.path.copy())

    def test_discovery_retains_outcomes_and_reports_diagnostic_timings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name = "test_timing_outcomes_fixture"
            self.addCleanup(sys.modules.pop, name, None)
            (root / f"{name}.py").write_text('''import unittest
class Examples(unittest.TestCase):
    def test_success(self):
        with self.subTest(value="private-parameter"):
            self.assertTrue(True)
    def test_failure(self):
        self.fail("private-failure-message")
    def test_error(self):
        raise RuntimeError("private-error-message")
    @unittest.skip("private-skip-reason")
    def test_skip(self): pass
    @unittest.expectedFailure
    def test_expected_failure(self): self.fail("expected")
    @unittest.expectedFailure
    def test_unexpected_success(self): pass
''', encoding="utf-8")
            report = root / "reports/timings.json"
            # Outer discovery/suite interval: 100 seconds; each test: 2 seconds.
            times = iter([0.0, *[float(value) for i in range(6) for value in (i * 3, i * 3 + 2)], 100.0])
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                status = subject.main([
                    "--timings-json", str(report), "discover", "-s", str(root),
                    "-t", str(root), "-v",
                ], clock=lambda: next(times))
            data = json.loads(report.read_text())
            self.assertEqual(status, 1)
            self.assertFalse(data["successful"])
            self.assertEqual(data["tests_run"], 6)
            for outcome in ("failures", "errors", "skipped", "expected_failures", "unexpected_successes"):
                self.assertEqual(data[outcome], 1, outcome)
            self.assertEqual(data["elapsed_seconds"], 100)
            self.assertEqual(data["test_seconds"], 12)
            self.assertEqual(data["other_seconds"], 88)
            self.assertEqual(len(data["tests"]), 6)
            self.assertTrue(all(item["seconds"] == 2 for item in data["tests"]))
            self.assertIn("FAILED (failures=1, errors=1", output.getvalue())
            self.assertIn("UNITTEST_TIMINGS", output.getvalue())
            self.assertNotIn("private", report.read_text())

    def test_cli_matches_standard_discovery_and_failfast_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "test_cli_fixture.py"
            for source, flags, expected, count in (
                ("self.assertTrue(True)", [], 0, 2),
                ("self.fail('expected failure')", [], 1, 2),
                ("self.fail('expected failure')", ["-f"], 1, 1),
                ("raise unittest.SkipTest('skip')", [], 0, 2),
            ):
                with self.subTest(source=source, flags=flags):
                    fixture.write_text(
                        "import unittest\nclass Examples(unittest.TestCase):\n"
                        f"    def test_first(self): {source}\n"
                        "    def test_second(self): self.assertTrue(True)\n",
                        encoding="utf-8",
                    )
                    args = ["discover", "-s", str(root), "-t", str(root), "-q", *flags]
                    standard = subprocess.run(
                        [sys.executable, "-m", "unittest", *args],
                        capture_output=True, text=True, timeout=10, check=False,
                    )
                    report = root / "timings.json"
                    timed = subprocess.run(
                        [sys.executable, "-m", "scripts.run_timed_unittest", "--timings-json", str(report), *args],
                        capture_output=True, text=True, timeout=10, check=False,
                    )
                    self.assertEqual(timed.returncode, expected, timed.stderr)
                    self.assertEqual(timed.returncode, standard.returncode)
                    self.assertIn(f"Ran {count} test", timed.stderr)
                    self.assertEqual(json.loads(report.read_text())["tests_run"], count)

    def test_class_fixture_error_remains_failure_without_completed_test(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name = "test_timing_class_fixture"
            self.addCleanup(sys.modules.pop, name, None)
            (root / f"{name}.py").write_text('''import unittest
class Examples(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise RuntimeError("private-fixture-error")
    def test_never_runs(self): pass
''', encoding="utf-8")
            report = root / "timings.json"
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                status = subject.main(["--timings-json", str(report), "discover", "-s", str(root), "-t", str(root)])
            data = json.loads(report.read_text())
            self.assertEqual(status, 1)
            self.assertEqual(data["errors"], 1)
            self.assertEqual(data["tests_run"], 0)
            self.assertEqual(data["tests"], [])
            self.assertGreater(data["other_seconds"], 0)
            self.assertNotIn("private-fixture-error", report.read_text())
