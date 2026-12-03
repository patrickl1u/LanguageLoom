"""Run every discovered unittest in module-preserving coverage workers."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from scripts.run_timed_unittest import test_inventory


def plan_shards(modules: dict[str, list[str]], workers: int, costs: dict) -> list[list[str]]:
    default = costs["default_seconds_per_test"]
    hints = costs["modules"]
    if any(not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0
           for value in (default, *hints.values())):
        raise ValueError("module scheduling costs must be positive finite numbers")
    estimates = {module: len(tests) * hints.get(module, default) for module, tests in modules.items()}
    shards: list[list[str]] = [[] for _ in range(min(workers, len(modules)))]
    weights = [0.0] * len(shards)
    for module in sorted(modules, key=lambda name: -estimates[name]):
        index = min(range(len(shards)), key=weights.__getitem__)
        shards[index].append(module)
        weights[index] += estimates[module]
    return shards


class InventoryRunner:
    def run(self, suite: unittest.TestSuite) -> unittest.TestResult:
        self.inventory = test_inventory(suite)
        self.modules: dict[str, list[str]] = {}

        def collect(test: unittest.TestSuite | unittest.TestCase) -> None:
            if isinstance(test, unittest.TestSuite):
                for child in test:
                    collect(child)
            else:
                self.modules.setdefault(type(test).__module__, []).extend(test_inventory(test))

        collect(suite)
        return unittest.TestResult()


def run_parallel(arguments: list[str], report_path: Path, workers: int) -> int:
    started = time.perf_counter()
    loader = unittest.TestLoader()
    collector = InventoryRunner()
    unittest.TestProgram(
        module=None, argv=[sys.argv[0], *arguments], testRunner=collector,
        testLoader=loader, exit=False,
    )
    if loader.errors:
        for error in loader.errors:
            print(error, file=sys.stderr)
        return 1
    # A module stays in one process so module/class fixture lifetimes and test
    # order remain those of ordinary unittest. No test selection is omitted.
    modules = collector.modules
    if not modules:
        raise ValueError("parallel discovery collected no tests")
    costs = {"default_seconds_per_test": 1, "modules": {}}
    shards = plan_shards(modules, workers, costs)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    worker_directory = report_path.parent / (report_path.stem + "-workers")
    worker_directory.mkdir(exist_ok=False)
    environment = os.environ.copy()
    environment["COVERAGE_FILE"] = str(Path(environment.get("COVERAGE_FILE", ".coverage")).resolve())

    def execute(index: int) -> tuple[int, dict | None]:
        timing_path = worker_directory / f"{index}.json"
        log_path = worker_directory / f"{index}.log"
        command = [
            sys.executable, "-m", "coverage", "run", "--parallel-mode",
            "-m", "scripts.run_timed_unittest", "--timings-json", str(timing_path),
            *(["-v"] if "-v" in arguments or "--verbose" in arguments else []),
            *(flag for flag in ("-f", "-b", "--locals") if flag in arguments),
            *(name for module in shards[index] for name in modules[module]),
        ]
        print(f"UNITTEST_WORKER_BEGIN index={index} modules={len(shards[index])}", flush=True)
        with log_path.open("w", encoding="utf-8") as output:
            process = subprocess.Popen(command, env=environment, stdout=output, stderr=subprocess.STDOUT)
            try:
                status = process.wait()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        print(log_path.read_text(encoding="utf-8"), end="", flush=True)
        print(f"UNITTEST_WORKER_END index={index} exit={status}", flush=True)
        return status, json.loads(timing_path.read_text()) if timing_path.exists() else None

    with ThreadPoolExecutor(max_workers=len(shards)) as executor:
        outcomes = list(executor.map(execute, range(len(shards))))
    reports = [report for _, report in outcomes if report is not None]
    observed = Counter(name for report in reports for name in report["collected_tests"])
    inventory_matches = observed == Counter(collector.inventory)
    successful = (
        inventory_matches and len(reports) == len(shards)
        and all(status == 0 and report is not None and report["successful"] for status, report in outcomes)
    )
    report = {
        "schema": "anki-builder-unittest-timings-v1",
        "successful": successful,
        "workers": len(shards),
        "inventory_matches": inventory_matches,
        "elapsed_seconds": time.perf_counter() - started,
        "test_seconds": sum(item["test_seconds"] for item in reports),
        "other_seconds": sum(item["other_seconds"] for item in reports),
        "collected_tests": collector.inventory,
        "tests": sorted(
            (test for item in reports for test in item["tests"]),
            key=lambda item: item["seconds"], reverse=True,
        ),
        **{key: sum(item[key] for item in reports) for key in (
            "tests_run", "failures", "errors", "skipped", "expected_failures", "unexpected_successes",
        )},
    }
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("UNITTEST_TIMINGS " + json.dumps({key: report[key] for key in (
        "tests_run", "elapsed_seconds", "workers", "inventory_matches", "successful",
    )}), flush=True)
    return 0 if successful else 1
