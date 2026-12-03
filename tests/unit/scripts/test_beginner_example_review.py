"""Bounded scheduling, shared cancellation and exact review identity contracts."""

import asyncio
from dataclasses import replace
import unittest

from scripts.beginner_example_review import (
    DIMENSIONS,
    ReviewBatch,
    ReviewCandidate,
    ReviewScheduler,
    validate_review,
)


def batch(term="甲"):
    return ReviewBatch(
        term,
        "selected",
        ("sibling",),
        (ReviewCandidate("row", "我学习中文。", "I study Chinese.", "fixture", "ref"),),
        "fixture-v1",
    )


def verdict(value="yes"):
    return {"row": dict.fromkeys(DIMENSIONS, value)}


class GatedReviewer:
    def __init__(self):
        self.started = asyncio.Queue()
        self.gates = {}
        self.active = 0
        self.calls = 0

    async def review(self, request):
        self.calls += 1
        self.active += 1
        self.gates[request.term] = asyncio.Event()
        await self.started.put(request.term)
        try:
            await self.gates[request.term].wait()
            return verdict()
        finally:
            self.active -= 1


class ImmediateReviewer:
    def __init__(self, response=None):
        self.response = verdict() if response is None else response
        self.calls = 0

    async def review(self, request):
        self.calls += 1
        return self.response


async def submit(scheduler, user, request):
    entered = asyncio.Event()

    async def run():
        entered.set()
        return await scheduler.review(user, request)

    task = asyncio.create_task(run())
    await entered.wait()
    return task


class ReviewSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_coalesced_caller_survives_original_cancellation(self):
        provider = GatedReviewer()
        scheduler = ReviewScheduler(provider)
        first = await submit(scheduler, "one", batch())
        self.assertEqual(await asyncio.wait_for(provider.started.get(), 1), "甲")
        second = await submit(scheduler, "two", batch())
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        self.assertEqual(provider.active, 1)
        provider.gates["甲"].set()
        outcome = await asyncio.wait_for(second, 1)
        self.assertEqual(outcome.status, "reviewed")
        self.assertTrue(outcome.shared)
        self.assertEqual(provider.calls, 1)
        await scheduler.close()
        self.assertEqual(
            scheduler.snapshot(), dict(jobs=0, active=0, waiters=0, users=0, cache=0)
        )

    async def test_fifo_capacity_and_per_user_limit_prevent_one_user_crowding_out_others(
        self,
    ):
        provider = GatedReviewer()
        scheduler = ReviewScheduler(provider, workers=1, capacity=3)
        first = await submit(scheduler, "one", batch("first"))
        await asyncio.wait_for(provider.started.get(), 1)
        self.assertEqual(
            (await scheduler.review("one", batch("extra"))).status, "user_busy"
        )
        second = await submit(scheduler, "two", batch("second"))
        third = await submit(scheduler, "three", batch("third"))
        self.assertEqual(
            (await scheduler.review("four", batch("overflow"))).status, "overloaded"
        )
        for name, next_name in (("first", "second"), ("second", "third")):
            provider.gates[name].set()
            self.assertEqual(
                await asyncio.wait_for(provider.started.get(), 1), next_name
            )
        provider.gates["third"].set()
        results = await asyncio.wait_for(asyncio.gather(first, second, third), 1)
        self.assertTrue(all(result.status == "reviewed" for result in results))
        self.assertGreater(results[1].queue_seconds, 0)
        await scheduler.close()
        self.assertEqual(provider.active, 0)

    async def test_queue_time_consumes_deadline_and_timed_out_work_is_cleaned_up(self):
        provider = GatedReviewer()
        scheduler = ReviewScheduler(provider, workers=1, capacity=3, budget=0.02)
        results = await asyncio.wait_for(
            asyncio.gather(
                *(scheduler.review(str(i), batch(str(i))) for i in range(3))
            ),
            1,
        )
        self.assertTrue(all(result.status == "timeout" for result in results))
        self.assertEqual(provider.active, 0)
        self.assertTrue(all(result.elapsed_seconds < 0.5 for result in results))
        self.assertGreater(results[-1].queue_seconds, 0)
        self.assertEqual(scheduler.snapshot()["jobs"], 0)
        self.assertEqual(scheduler.snapshot()["cache"], 0)
        await scheduler.close()
        with self.assertRaises(ValueError):
            ReviewScheduler(provider, budget=8.01)

    async def test_provider_returning_after_cancellation_cannot_publish_late_success(
        self,
    ):
        class LateReviewer:
            async def review(self, request):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return verdict()

        scheduler = ReviewScheduler(LateReviewer(), budget=0.01)
        result = await asyncio.wait_for(scheduler.review("one", batch()), 1)
        self.assertEqual(result.status, "timeout")
        self.assertEqual(result.verdicts, {})
        self.assertEqual(scheduler.snapshot()["cache"], 0)
        await scheduler.close()

    async def test_callers_cannot_mutate_shared_cached_verdicts(self):
        scheduler = ReviewScheduler(ImmediateReviewer())
        first = await scheduler.review("one", batch())
        first.verdicts["row"]["sense"] = "no"
        second = await scheduler.review("two", batch())
        self.assertEqual(second.verdicts["row"]["sense"], "yes")
        second.verdicts.clear()
        third = await scheduler.review("three", batch())
        self.assertEqual(third.verdicts["row"]["sense"], "yes")
        await scheduler.close()

    async def test_last_waiter_cancellation_and_close_stop_provider_work(self):
        for close in (False, True):
            with self.subTest(close=close):
                provider = GatedReviewer()
                scheduler = ReviewScheduler(provider)
                task = await submit(scheduler, "one", batch())
                await asyncio.wait_for(provider.started.get(), 1)
                if close:
                    await scheduler.close()
                else:
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await scheduler.close()
                self.assertEqual(provider.active, 0)
                self.assertEqual(
                    scheduler.snapshot(),
                    dict(jobs=0, active=0, waiters=0, users=0, cache=0),
                )
                self.assertEqual(
                    (await scheduler.review("one", batch())).status, "closed"
                )

    async def test_waiter_count_is_bounded_even_when_work_coalesces(self):
        provider = GatedReviewer()
        scheduler = ReviewScheduler(provider, max_waiters=2)
        first = await submit(scheduler, "one", batch())
        await asyncio.wait_for(provider.started.get(), 1)
        second = await submit(scheduler, "two", batch())
        self.assertEqual(
            (await scheduler.review("three", batch())).status, "overloaded"
        )
        provider.gates["甲"].set()
        await asyncio.gather(first, second)
        await scheduler.close()

    async def test_cache_keys_include_meaning_release_text_translation_and_siblings(
        self,
    ):
        provider = ImmediateReviewer()
        scheduler = ReviewScheduler(provider, cache_size=2)
        original = batch()
        self.assertEqual((await scheduler.review("one", original)).status, "reviewed")
        self.assertEqual((await scheduler.review("two", original)).status, "cached")
        variants = [
            replace(original, selected_sense="another"),
            replace(original, corpus_release="v2"),
            replace(original, sibling_senses=("other",)),
            replace(
                original,
                candidates=(replace(original.candidates[0], text="别的句子。"),),
            ),
            replace(
                original,
                candidates=(
                    replace(original.candidates[0], translation="Another translation."),
                ),
            ),
        ]
        for request in variants:
            self.assertEqual(
                (await scheduler.review("one", request)).status, "reviewed"
            )
        self.assertEqual(provider.calls, 6)
        self.assertEqual(scheduler.snapshot()["cache"], 2)
        self.assertEqual((await scheduler.review("one", original)).status, "reviewed")
        await scheduler.close()
        scheduler = ReviewScheduler(provider, cache_ttl=0)
        await scheduler.review("one", original)
        self.assertEqual((await scheduler.review("one", original)).status, "reviewed")
        await scheduler.close()

    async def test_invalid_responses_never_become_positive_or_cached(self):
        for response in (
            {},
            {"wrong-id": verdict()["row"]},
            {"row": {"sense": "yes"}},
            {"row": dict.fromkeys(DIMENSIONS, "maybe")},
            [],
        ):
            with self.subTest(response=response):
                provider = ImmediateReviewer(response)
                scheduler = ReviewScheduler(provider)
                for _ in range(2):
                    self.assertEqual(
                        (await scheduler.review("one", batch())).status, "invalid"
                    )
                self.assertEqual(provider.calls, 2)
                await scheduler.close()

    def test_shortlist_bound_and_unknown_translation_cannot_be_overruled(self):
        original = batch()
        with self.assertRaises(ValueError):
            replace(original, candidates=())
        with self.assertRaises(ValueError):
            replace(
                original,
                candidates=tuple(
                    replace(original.candidates[0], id=str(i)) for i in range(13)
                ),
            )
        missing = replace(
            original, candidates=(replace(original.candidates[0], translation=""),)
        )
        self.assertEqual(
            validate_review(missing, verdict())["row"]["alignment"], "unknown"
        )
        self.assertIn("sibling", original.prompt())
        self.assertIn("Do not rewrite", original.prompt())
