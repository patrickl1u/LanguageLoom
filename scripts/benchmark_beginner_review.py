"""Local scheduler exercise with an artificial provider, NOT model performance."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, replace
import json
from pathlib import Path

from scripts.beginner_example_quality import (
    fast_rank,
    balanced_pool,
    load_cases,
    review_batch,
)
from scripts.beginner_example_review import DIMENSIONS, ReviewScheduler


class ArtificialReviewer:
    def __init__(self, service_seconds: float):
        self.service_seconds = service_seconds
        self.started = []
        self.active = 0
        self.peak_active = 0

    async def review(self, batch):
        self.started.append(batch.term)
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            # A sleep is intentional here: queue/deadline behavior is the subject.
            await asyncio.sleep(self.service_seconds)
            return {
                row.id: dict.fromkeys(DIMENSIONS, "unknown") for row in batch.candidates
            }
        finally:
            self.active -= 1


def percentile95(values):
    return sorted(values)[max(0, (95 * len(values) + 99) // 100 - 1)]


async def exercise(users: int, *, budget: float = 8.0, service_seconds: float = 0.01):
    case = next(case for case in load_cases() if case.id == "constructed-common-study")
    batch = review_batch(case, fast_rank(case, balanced_pool(case)))
    provider = ArtificialReviewer(service_seconds)
    scheduler = ReviewScheduler(provider, budget=budget)
    results = await asyncio.gather(
        *(
            scheduler.review(f"user-{i}", replace(batch, term=f"request-{i}"))
            for i in range(users)
        )
    )
    await scheduler.close()
    admitted = [r for r in results if r.status != "overloaded"]
    return {
        "users": users,
        "artificial_service_seconds": service_seconds,
        "deadline_seconds": budget,
        "workers": 2,
        "capacity": 8,
        "completed": sum(r.status == "reviewed" for r in results),
        "overloaded": sum(r.status == "overloaded" for r in results),
        "timeouts": sum(r.status == "timeout" for r in results),
        "queue_p95_seconds": percentile95([r.queue_seconds for r in admitted]),
        "inference_p95_seconds": percentile95([r.inference_seconds for r in admitted]),
        "total_p95_seconds": percentile95([r.elapsed_seconds for r in admitted]),
        "start_order": provider.started,
        "peak_active": provider.peak_active,
        "cleanup": scheduler.snapshot() | {"provider_active": provider.active},
        "outcomes": [
            asdict(r) | {"verdicts": "omitted artificial verdicts"} for r in results
        ],
    }


async def benchmark():
    return {
        "scope": "local scheduling only; artificial async provider; no network/model",
        "real_model_performance": "unmeasured",
        "integration_gate": "not evaluated: >=90% real review completion within 8s at five users and independent top-three quality gain required",
        "normal": [await exercise(n) for n in (1, 2, 5, 10)],
        "deadline_pressure": await exercise(5, budget=0.03, service_seconds=0.1),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(
        json.dumps(asyncio.run(benchmark()), indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
