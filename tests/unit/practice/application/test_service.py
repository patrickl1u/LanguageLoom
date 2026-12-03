"""Tests for practice application service card selection."""

from __future__ import annotations

import unittest
from contextlib import contextmanager

from anki_builder_app.practice.application.ports import PracticeAnkiAccess
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.domain.models import (
    CardProgress,
    PracticeCard,
    QuizAttempt,
    ReadingDrill,
    ReadingGrade,
    ReadingGradeItem,
    WritingDrill,
    WritingGrade,
    WritingGradeItem,
)
from anki_builder_app.practice.domain.activity import WritingProgressReport


class PracticeServiceTests(unittest.TestCase):
    def test_find_cards_uses_scoped_anki_access(self) -> None:
        repository = FakeRepository()
        repository.search_results = [_card(9, "match", "match")]
        service = _service(repository)

        self.assertEqual(service.find_cards("match"), repository.search_results)
        self.assertEqual(service.anki.operations, ["practice_find_cards"])

    def test_reading_drill_uses_missed_due_then_weak_cards(self) -> None:
        repository = FakeRepository()
        reading_provider = CapturingReadingProvider()
        service = _service(repository, reading_provider=reading_provider)

        drill = service.create_reading_drill(count=3, user_id=123)

        self.assertIsNotNone(drill)
        self.assertEqual([card.note_id for card in reading_provider.cards], [1, 2, 3])

    def test_writing_drill_uses_due_cards_before_weak_cards(self) -> None:
        repository = FakeRepository()
        writing_provider = CapturingWritingProvider()
        service = _service(repository, writing_provider=writing_provider)

        drill = service.create_writing_drill(count=3)

        self.assertIsNotNone(drill)
        self.assertEqual([card.note_id for card in writing_provider.cards], [1, 2, 3])

    def test_daily_plan_uses_exact_counts_and_syncs_once(self) -> None:
        repository = FakeRepository()
        sync = NoopSyncPolicy()
        service = _service(repository, sync_policy=sync)

        plan = service.daily_plan()

        self.assertEqual((plan.due_count, plan.missed_count, plan.weak_count), (1, 1, 1))
        self.assertEqual(sync.calls, 1)

    def test_create_quiz_returns_prompt_or_none_from_direct_lookup(self) -> None:
        repository = FakeRepository()
        repository.found = _card(4, "\u76ee\u6a19", "target")
        service = _service(repository)

        prompt = service.create_quiz("target")

        self.assertIsNotNone(prompt)
        assert prompt is not None
        self.assertIn("____", prompt.prompt_text)
        repository.found = None
        self.assertIsNone(service.create_quiz("missing"))

    def test_quiz_variants_skip_unusable_cards_and_sync(self) -> None:
        repository = FakeRepository()
        repository.due = [_card(10, "blank", "blank", example=""), _card(11, "due", "due")]
        repository.missed = [_card(12, "blank", "blank", example=""), _card(13, "missed", "missed")]
        repository.weak = [_card(14, "blank", "blank", example=""), _card(15, "weak", "weak")]
        sync = NoopSyncPolicy()
        service = _service(repository, sync_policy=sync)

        self.assertEqual(service.create_due_quiz().card.note_id, 11)
        self.assertEqual(service.create_missed_quiz(days=3).card.note_id, 13)
        self.assertEqual(service.create_weak_quiz().card.note_id, 15)
        self.assertEqual([prompt.card.note_id for prompt in service.create_weak_quizzes(1)], [15])
        self.assertEqual(sync.calls, 4)

    def test_empty_repositories_return_no_quiz_or_drills(self) -> None:
        repository = FakeRepository()
        repository.due = []
        repository.missed = []
        repository.weak = []
        service = _service(repository)

        self.assertIsNone(service.create_due_quiz())
        self.assertIsNone(service.create_missed_quiz())
        self.assertIsNone(service.create_weak_quiz())
        self.assertIsNone(service.create_reading_drill(days=0, count=0))
        self.assertIsNone(service.create_writing_drill(days=0, count=0))

    def test_reading_audio_and_writing_grades_delegate_to_providers(self) -> None:
        repository = FakeRepository()
        reading_provider = CapturingReadingProvider()
        writing_provider = CapturingWritingProvider()
        service = _service(
            repository,
            reading_provider=reading_provider,
            writing_provider=writing_provider,
        )

        reading = service.create_audio_passage_drill(days=0, count=0, user_id=7)
        assert reading is not None
        reading_grade = service.grade_reading_answers(reading, ("answer",))
        writing = service.create_writing_drill(days=0, count=0)
        assert writing is not None
        writing_grade = service.grade_writing_answer(writing, "answer")

        self.assertEqual(reading_provider.user_id, 7)
        self.assertEqual(reading_provider.answers, ("answer",))
        self.assertEqual(reading_grade.score, 1.0)
        self.assertEqual(writing_provider.answer, "answer")
        self.assertEqual(writing_grade.score, 1.0)

    def test_progress_lists_sync_and_weak_cards_are_ranked(self) -> None:
        repository = FakeRepository()
        repository.weak_progress = [
            (_card(20, "low", "low"), (_progress(20, lapses=1),)),
            (_card(21, "high", "high"), (_progress(21, lapses=6, failed_today=True),)),
        ]
        sync = NoopSyncPolicy()
        service = _service(repository, sync_policy=sync)

        self.assertEqual([card.note_id for card in service.due_cards()], [2])
        self.assertEqual([card.note_id for card in service.missed_cards(days=2)], [1])
        self.assertEqual([item.card.note_id for item in service.weak_cards()], [21, 20])
        self.assertEqual(sync.calls, 3)

    def test_prefetch_candidates_syncs_once_and_removes_duplicates(self) -> None:
        repository = FakeRepository()
        duplicate = _card(1, "duplicate", "duplicate")
        repository.missed = [duplicate, _card(2, "missed", "missed")]
        repository.weak_progress = [
            (duplicate, (_progress(1, lapses=5),)),
            (_card(3, "weak", "weak"), (_progress(3, lapses=4),)),
        ]
        sync = NoopSyncPolicy()
        service = _service(repository, sync_policy=sync)

        cards = service.prefetch_candidates(days=4, limit=3)

        self.assertEqual([card.note_id for card in cards], [1, 2, 3])
        self.assertEqual(sync.calls, 1)
        self.assertEqual(service.anki.operations, ["practice_prefetch_candidates"])

    def test_writing_progress_clamps_days(self) -> None:
        activity_log = FakeActivityLog()
        service = _service(FakeRepository(), activity_log=activity_log)
        report = service.writing_progress_report(7, days=999)

        self.assertEqual(report.attempts, 1)
        self.assertEqual(activity_log.requests, [(7, 365)])

    def test_grade_quiz_answer_uses_policy(self) -> None:
        service = _service(FakeRepository())
        prompt = service.create_quiz("missing")
        self.assertIsNone(prompt)
        prompt = service.create_due_quiz()
        assert prompt is not None

        result = service.grade_quiz_answer(QuizAttempt(prompt=prompt, answer=prompt.card.simplified))

        self.assertTrue(result.correct)


class FakeRepository:
    def __init__(self) -> None:
        self.missed = [_card(1, "\u932f\u984c", "\u9519\u9898")]
        self.due = [_card(2, "\u5230\u671f", "\u5230\u671f")]
        self.weak = [_card(3, "\u8584\u5f31", "\u8584\u5f31")]
        self.weak_progress: list[tuple[PracticeCard, tuple[CardProgress, ...]]] | None = None
        self.found: PracticeCard | None = None
        self.search_results: list[PracticeCard] = []

    def count_due_cards(self) -> int:
        return len(self.due)

    def count_missed_cards(self, days: int = 1) -> int:
        del days
        return len(self.missed)

    def get_due_cards(self, limit: int = 10):
        return [(card, ()) for card in self.due[:limit]]

    def get_missed_cards(self, days: int = 1, limit: int = 10):
        del days
        return [(card, ()) for card in self.missed[:limit]]

    def get_candidate_weak_cards(self, limit: int = 50):
        if self.weak_progress is not None:
            return self.weak_progress[:limit]
        return [(card, ()) for card in self.weak[:limit]]

    def find_cards(self, word: str):
        del word
        return self.search_results

    def find_one(self, word: str):
        del word
        return self.found


class NoopSyncPolicy:
    def __init__(self) -> None:
        self.calls = 0

    def ensure_fresh_progress(self) -> None:
        self.calls += 1


class CapturingReadingProvider:
    def __init__(self) -> None:
        self.cards: tuple[PracticeCard, ...] = ()
        self.user_id: int | None = None
        self.answers: tuple[str, ...] = ()

    def generate(self, cards: tuple[PracticeCard, ...], user_id: int | None = None) -> ReadingDrill:
        self.user_id = user_id
        self.cards = cards
        return ReadingDrill(cards=cards, passage="", questions=())

    def grade(self, drill: ReadingDrill, answers: tuple[str, ...]) -> ReadingGrade:
        del drill
        self.answers = answers
        return ReadingGrade(
            results=(ReadingGradeItem(1, True, "good"),),
            score=1.0,
            overall_feedback="good",
        )


class CapturingWritingProvider:
    def __init__(self) -> None:
        self.cards: tuple[PracticeCard, ...] = ()
        self.answer = ""

    def generate(self, cards: tuple[PracticeCard, ...]) -> WritingDrill:
        self.cards = cards
        return WritingDrill(cards=cards, prompt_text="")

    def grade(self, drill: WritingDrill, answer: str) -> WritingGrade:
        del drill
        self.answer = answer
        return WritingGrade(
            results=(WritingGradeItem("word", True, True, "good"),),
            score=1.0,
            overall_feedback="good",
        )


class FakeActivityLog:
    def __init__(self) -> None:
        self.requests: list[tuple[int, int]] = []

    def writing_progress_report(self, user_id: int, days: int = 30) -> WritingProgressReport:
        self.requests.append((user_id, days))
        return WritingProgressReport(1, 1.0, 1.0, 1.0, (), (), (), "UTC")


class UnusedLLMProvider:
    def generate(self, system_prompt: str, user_prompt: str) -> str:
        raise AssertionError("LLM should not be called")


def _service(
    repository: FakeRepository,
    *,
    reading_provider: CapturingReadingProvider | None = None,
    writing_provider: CapturingWritingProvider | None = None,
    sync_policy: NoopSyncPolicy | None = None,
    activity_log: FakeActivityLog | None = None,
) -> PracticeService:
    return PracticeService(
        anki=StaticAnkiUnitOfWork(
            repository,
            sync_policy or NoopSyncPolicy(),
        ),
        llm_provider=UnusedLLMProvider(),
        reading_provider=reading_provider or CapturingReadingProvider(),
        writing_provider=writing_provider or CapturingWritingProvider(),
        activity_log=activity_log or FakeActivityLog(),
    )


class StaticAnkiUnitOfWork:
    def __init__(self, repository, sync_policy) -> None:
        self.repository = repository
        self.sync_policy = sync_policy
        self.operations: list[str] = []

    @contextmanager
    def open(self, operation_name: str):
        self.operations.append(operation_name)
        yield PracticeAnkiAccess(
            repository=self.repository,
            sync_policy=self.sync_policy,
        )


def _card(
    note_id: int,
    traditional: str,
    simplified: str,
    *,
    example: str | None = None,
) -> PracticeCard:
    return PracticeCard(
        note_id=note_id,
        note_key=str(note_id),
        traditional=traditional,
        simplified=simplified,
        pos="n",
        pinyin="pin1 yin1",
        definition_html="definition",
        definition_text="definition",
        example_html=example if example is not None else f"{simplified}\u7684\u4f8b\u53e5\u3002",
        example_text=example if example is not None else f"{simplified}\u7684\u4f8b\u53e5\u3002",
        alt_forms=(),
        fields={},
    )


def _progress(note_id: int, *, lapses: int, failed_today: bool = False) -> CardProgress:
    return CardProgress(
        card_id=note_id * 10,
        note_id=note_id,
        queue=2,
        card_type=2,
        due=1,
        interval=2,
        factor=2500,
        reps=3,
        lapses=lapses,
        failed_today=failed_today,
    )


if __name__ == "__main__":
    unittest.main()
