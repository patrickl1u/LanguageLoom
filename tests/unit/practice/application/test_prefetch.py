"""Tests for practice passage prefetching."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from anki_builder_app.practice.application.prefetch import PracticePassagePrefetcher
from anki_builder_app.practice.domain.models import PracticeCard


class PracticePassagePrefetcherTests(unittest.TestCase):
    def test_cooperative_stop_skips_remaining_passages_and_question_calls(self):
        service = FakeService(missed=[_card(1), _card(2)])
        cache = FakeCache()
        provider = FakeContextProvider({
            1: [("source", "one", "anchor", "passage"), ("source", "two", "anchor", "passage")],
            2: [("source", "three", "anchor", "passage")],
        })
        prefetcher = PracticePassagePrefetcher(service, cache, provider)
        with patch("anki_builder_app.practice.application.prefetch.generate_questions_json") as generate:
            result = prefetcher.prefetch_for_user(
                7, generate_questions=True, stop_requested=lambda: bool(cache.drafts),
            )
        self.assertEqual(result.inserted_passages, 1)
        self.assertEqual(len(cache.drafts), 1)
        generate.assert_not_called()

    def test_prefetch_syncs_deduplicates_cards_and_clamps_limits(self) -> None:
        first = _card(1)
        duplicate = _card(1)
        second = _card(2)
        service = FakeService(missed=[first], weak=[duplicate, second])
        cache = FakeCache()
        provider = FakeContextProvider({1: [("source", "one", "anchor", "passage")]})
        prefetcher = PracticePassagePrefetcher(service, cache, provider)

        result = prefetcher.prefetch_for_user(7, card_limit=0, passages_per_card=0)

        self.assertEqual(service.sync.calls, 1)
        self.assertEqual(service.missed_requests, [(1, 1)])
        self.assertEqual(result.scanned_cards, 1)
        self.assertEqual(result.inserted_passages, 1)
        self.assertEqual(provider.limits, [1])
        self.assertEqual(cache.drafts[0].user_id, 7)

    def test_prefetch_counts_inserted_and_existing_question_updates(self) -> None:
        service = FakeService(missed=[_card(1)])
        cache = FakeCache(insert_results=[True, False], update_result=True)
        provider = FakeContextProvider(
            {
                1: [
                    ("source", "one", "anchor one", "passage one"),
                    ("source", "two", "anchor two", "passage two"),
                ]
            }
        )
        prefetcher = PracticePassagePrefetcher(service, cache, provider, persona_prompt="persona")

        with patch(
            "anki_builder_app.practice.application.prefetch.generate_questions_json",
            side_effect=["questions one", "questions two"],
        ) as generate:
            result = prefetcher.prefetch_for_user(7, generate_questions=True)

        self.assertEqual(result.inserted_passages, 1)
        self.assertEqual(result.generated_questions, 2)
        self.assertEqual(result.question_failures, 0)
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(cache.question_updates[0][-1], "questions one")

    def test_question_failures_are_counted_without_stopping_other_cards(self) -> None:
        service = FakeService(missed=[_card(1), _card(2)])
        cache = FakeCache(insert_results=[True, True], update_result=False)
        provider = FakeContextProvider(
            {
                1: [("source", "one", "anchor", "passage one")],
                2: [("source", "two", "anchor", "passage two")],
            }
        )
        prefetcher = PracticePassagePrefetcher(service, cache, provider)

        with patch(
            "anki_builder_app.practice.application.prefetch.generate_questions_json",
            side_effect=[RuntimeError("provider failed"), "questions"],
        ):
            result = prefetcher.prefetch_for_user(7, generate_questions=True)

        self.assertEqual(result.inserted_passages, 2)
        self.assertEqual(result.generated_questions, 0)
        self.assertEqual(result.question_failures, 1)

    def test_disabled_question_generation_never_calls_provider(self) -> None:
        service = FakeService(missed=[_card(1)])
        cache = FakeCache()
        provider = FakeContextProvider({1: [("source", "one", "anchor", "passage")]})
        prefetcher = PracticePassagePrefetcher(service, cache, provider)

        with patch(
            "anki_builder_app.practice.application.prefetch.generate_questions_json"
        ) as generate:
            result = prefetcher.prefetch_for_user(7, generate_questions=False)

        generate.assert_not_called()
        self.assertEqual(result.generated_questions, 0)
        self.assertEqual(result.ready_passages, 1)

class FakeService:
    def __init__(self, *, missed: list[PracticeCard], weak: list[PracticeCard] | None = None) -> None:
        self.missed = missed
        self.weak = weak or []
        self.sync = SimpleNamespace(calls=0)
        self.llm_provider = object()
        self.missed_requests: list[tuple[int, int]] = []

    def _sync(self) -> None:
        self.sync.calls += 1

    def prefetch_candidates(
        self,
        *,
        days: int,
        limit: int,
    ) -> list[PracticeCard]:
        self._sync()
        self.missed_requests.append((days, limit))
        cards = [*self.missed, *self.weak]
        unique: dict[int, PracticeCard] = {}
        for card in cards:
            unique.setdefault(card.note_id, card)
        return list(unique.values())[:limit]


class FakeCache:
    def __init__(
        self,
        *,
        insert_results: list[bool] | None = None,
        update_result: bool = True,
    ) -> None:
        self.insert_results = list(insert_results or [])
        self.update_result = update_result
        self.drafts = []
        self.question_updates: list[tuple] = []

    def insert_ready(self, draft) -> bool:
        self.drafts.append(draft)
        if self.insert_results:
            return self.insert_results.pop(0)
        return True

    def update_questions(self, user_id, note_id, source, ref, questions_json) -> bool:
        self.question_updates.append((user_id, note_id, source, ref, questions_json))
        return self.update_result

    def ready_count_for_user(self, user_id: int) -> int:
        del user_id
        return sum(1 for _ in self.drafts)


class FakeContextProvider:
    def __init__(self, contexts: dict[int, list[tuple[str, str, str, str]]]) -> None:
        self.contexts = contexts
        self.limits: list[int] = []

    def contexts_for_card(self, card: PracticeCard, *, limit: int):
        self.limits.append(limit)
        return self.contexts.get(card.note_id, [])[:limit]


def _card(note_id: int, *, word: str = "word") -> PracticeCard:
    return PracticeCard(
        note_id=note_id,
        note_key=str(note_id),
        traditional=word,
        simplified=word,
        pos="n",
        pinyin="",
        definition_html="definition",
        definition_text="definition",
        example_html="example",
        example_text="example",
        alt_forms=(),
        fields={},
    )


if __name__ == "__main__":
    unittest.main()
