"""Run ordinary unittest discovery with an additional diagnostic timing report."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import json
from pathlib import Path
import sys
import time
from typing import Any
import unittest


def test_inventory(suite: unittest.TestSuite | unittest.TestCase) -> list[str]:
    if isinstance(suite, unittest.TestSuite):
        return [name for child in suite for name in test_inventory(child)]
    return [f"{type(suite).__module__}.{type(suite).__qualname__}.{suite._testMethodName}"]


class TimedResult(unittest.TextTestResult):
    def __init__(self, *args: Any, clock: Callable[[], float], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.clock = clock
        self.timings: list[dict[str, Any]] = []
        self.collected_tests: list[str] = []
        self.started = 0.0

    def startTest(self, test: unittest.TestCase) -> None:
        self.started = self.clock()
        super().startTest(test)

    def stopTest(self, test: unittest.TestCase) -> None:
        elapsed = self.clock() - self.started
        # Class/method names avoid including custom IDs or subtest parameters.
        self.timings.append({
            "test": f"{type(test).__module__}.{type(test).__qualname__}.{test._testMethodName}",
            "seconds": elapsed,
        })
        super().stopTest(test)


class TimedRunner(unittest.TextTestRunner):
    def __init__(self, *args: Any, clock: Callable[[], float], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.clock = clock

    def _makeResult(self) -> TimedResult:
        return TimedResult(self.stream, self.descriptions, self.verbosity, clock=self.clock)

    def run(self, test: unittest.TestSuite | unittest.TestCase) -> TimedResult:
        inventory = test_inventory(test)
        result = super().run(test)
        result.collected_tests = inventory
        return result


def main(
    argv: Sequence[str] | None = None,
    *,
    clock: Callable[[], float] = time.perf_counter,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--timings-json", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    options, unittest_args = parser.parse_known_args(arguments)
    if options.workers < 1:
        parser.error("--workers must be positive")
    if options.workers > 1:
        from scripts.parallel_unittest import run_parallel

        return run_parallel(unittest_args, options.timings_json, options.workers)
    class Runner(TimedRunner):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, clock=clock, **kwargs)

    started = clock()
    program = unittest.TestProgram(
        module=None, argv=[sys.argv[0], *unittest_args], testRunner=Runner,
        testLoader=unittest.TestLoader(), exit=False,
    )
    result = program.result
    elapsed = clock() - started
    test_seconds = sum(item["seconds"] for item in result.timings)
    report = {
        "schema": "anki-builder-unittest-timings-v1",
        "successful": result.wasSuccessful(),
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "elapsed_seconds": elapsed,
        "test_seconds": test_seconds,
        "other_seconds": max(0.0, elapsed - test_seconds),
        "tests": sorted(result.timings, key=lambda item: item["seconds"], reverse=True),
        "collected_tests": result.collected_tests,
    }
    options.timings_json.parent.mkdir(parents=True, exist_ok=True)
    options.timings_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("UNITTEST_TIMINGS " + json.dumps({
        key: report[key] for key in ("tests_run", "elapsed_seconds", "other_seconds")
    }))
    for item in report["tests"][:20]:
        print("UNITTEST_SLOW_TEST " + json.dumps(item))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
