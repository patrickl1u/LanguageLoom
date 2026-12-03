"""Concurrent public fetches share work without sharing caller-owned data."""

from __future__ import annotations

import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from anki_builder_app.content.dictionaries.entry_cache import DictionaryEntryCache


class DictionaryEntryCacheTests(unittest.TestCase):
    def test_duplicate_fetch_waits_but_other_terms_progress_and_results_are_isolated(self) -> None:
        cache = DictionaryEntryCache()
        entered, release, waiting = Event(), Event(), Event()
        loads = []

        class ObservedFuture(Future):
            def result(self, timeout=None):
                if not self.done():
                    waiting.set()
                return super().result(timeout)

        def load():
            loads.append("term")
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release fetch")
            return [{"senses": [{"glosses": ["meaning"]}]}]

        with (
            patch("anki_builder_app.content.dictionaries.entry_cache.Future", ObservedFuture),
            ThreadPoolExecutor(max_workers=3) as pool,
        ):
            first = pool.submit(cache.get, "term", load)
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(cache.get, "term", load)
                self.assertTrue(waiting.wait(5))
                other = pool.submit(cache.get, "other", lambda: [])
                self.assertEqual(other.result(timeout=5), [])
            finally:
                release.set()
            first_rows, second_rows = first.result(5), second.result(5)

        first_rows[0]["senses"][0]["glosses"].append("edit")
        self.assertEqual(second_rows[0]["senses"][0]["glosses"], ["meaning"])
        self.assertEqual(cache.get("term", load), second_rows)
        self.assertEqual(loads, ["term"])

    def test_failed_fetch_releases_all_waiters_and_next_request_can_retry(self) -> None:
        for error in (RuntimeError("transport failed"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                cache = DictionaryEntryCache()
                entered, release, waiting = Event(), Event(), Event()

                class ObservedFuture(Future):
                    def result(self, timeout=None, *, waiting=waiting):
                        if not self.done():
                            waiting.set()
                        return super().result(timeout)

                def fail(*, entered=entered, release=release, error=error):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test did not release fetch")
                    raise error

                with (
                    patch("anki_builder_app.content.dictionaries.entry_cache.Future", ObservedFuture),
                    ThreadPoolExecutor(max_workers=2) as pool,
                ):
                    first = pool.submit(cache.get, "term", fail)
                    try:
                        self.assertTrue(entered.wait(5))
                        second = pool.submit(cache.get, "term", fail)
                        self.assertTrue(waiting.wait(5))
                    finally:
                        release.set()
                    for result in (first, second):
                        with self.assertRaises(type(error)):
                            result.result(5)
                self.assertEqual(cache.get("term", lambda: [{"word": "term"}]), [{"word": "term"}])
