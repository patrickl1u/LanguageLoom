"""Facade service for practice card lookup and drills."""

from __future__ import annotations

from collections.abc import Iterable

from anki_builder_app.practice.application.ports import (
    PracticeActivityLog,
    PracticeAnkiUnitOfWork,
    PracticeCardRepository,
    PracticeLLMProvider,
)
from anki_builder_app.practice.domain.activity import WritingProgressReport
from anki_builder_app.practice.domain.models import (
    PracticeCard,
    PracticePlan,
    QuizAttempt,
    QuizPrompt,
    QuizResult,
    ReadingDrill,
    ReadingGrade,
    WeakPracticeCard,
    WritingDrill,
    WritingGrade,
)
from anki_builder_app.practice.domain.quiz_policy import build_quiz_prompt, grade_quiz_attempt
from anki_builder_app.practice.domain.study_policy import (
    build_daily_plan,
    cards_with_examples,
    score_weak_card,
)

from .reading import ReadingDrillProvider
from .writing import WritingDrillProvider


class PracticeService:
    """Coordinate practice card lookup and exercise workflows."""

    def __init__(
        self,
        *,
        anki: PracticeAnkiUnitOfWork,
        llm_provider: PracticeLLMProvider,
        reading_provider: ReadingDrillProvider,
        writing_provider: WritingDrillProvider,
        activity_log: PracticeActivityLog,
        persona_prompt: str = "",
    ) -> None:
        self.anki = anki
        self.llm_provider = llm_provider
        self.reading_provider = reading_provider
        self.writing_provider = writing_provider
        self.activity_log = activity_log
        self.persona_prompt = persona_prompt

    def find_cards(self, word: str) -> list[PracticeCard]:
        """Return practice cards matching a user search word."""
        with self.anki.open("practice_find_cards") as access:
            return access.repository.find_cards(word)

    def daily_plan(self) -> PracticePlan:
        """Return a recommended study plan from current Anki progress."""
        with self.anki.open("practice_daily_plan") as access:
            access.sync_policy.ensure_fresh_progress()
            due_count = access.repository.count_due_cards()
            missed_count = access.repository.count_missed_cards(days=1)
            weak_cards = self._weak_cards_without_sync(
                access.repository,
                limit=25,
            )
        return build_daily_plan(
            due_count=due_count,
            missed_count=missed_count,
            weak_count=len(weak_cards),
        )

    def create_quiz(self, word: str) -> QuizPrompt | None:
        """Return a fill-in-the-blank quiz for the first matching card."""
        with self.anki.open("practice_create_quiz") as access:
            card = access.repository.find_one(word)
        return build_quiz_prompt(card, [])

    def create_weak_quiz(self) -> QuizPrompt | None:
        """Return a fill-in-the-blank quiz for the weakest card with an example."""
        with self.anki.open("practice_create_weak_quiz") as access:
            access.sync_policy.ensure_fresh_progress()
            quizzes = self._weak_quizzes_without_sync(
                access.repository,
                count=1,
            )
        return quizzes[0] if quizzes else None

    def create_weak_quizzes(self, count: int = 5) -> list[QuizPrompt]:
        """Return fill-in-the-blank quizzes for weak cards with examples."""
        with self.anki.open("practice_create_weak_quizzes") as access:
            access.sync_policy.ensure_fresh_progress()
            return self._weak_quizzes_without_sync(
                access.repository,
                count=count,
            )

    def _weak_quizzes_without_sync(
        self,
        repository: PracticeCardRepository,
        count: int,
    ) -> list[QuizPrompt]:
        quizzes: list[QuizPrompt] = []
        weak_cards = [
            item.card
            for item in self._weak_cards_without_sync(repository, limit=50)
        ]
        for card in weak_cards:
            prompt = build_quiz_prompt(card, weak_cards)
            if prompt is None:
                continue
            quizzes.append(prompt)
            if len(quizzes) >= count:
                break
        return quizzes

    def create_due_quiz(self) -> QuizPrompt | None:
        """Return a fill-in-the-blank quiz for the first due card with an example."""
        with self.anki.open("practice_create_due_quiz") as access:
            access.sync_policy.ensure_fresh_progress()
            cards = self._due_cards_without_sync(
                access.repository,
                limit=50,
            )
        for card in cards:
            prompt = build_quiz_prompt(card, cards)
            if prompt is not None:
                return prompt
        return None

    def create_missed_quiz(self, days: int = 1) -> QuizPrompt | None:
        """Return a fill-in-the-blank quiz for a recently missed card with an example."""
        with self.anki.open("practice_create_missed_quiz") as access:
            access.sync_policy.ensure_fresh_progress()
            cards = self._missed_cards_without_sync(
                access.repository,
                days=days,
                limit=50,
            )
        for card in cards:
            prompt = build_quiz_prompt(card, cards)
            if prompt is not None:
                return prompt
        return None

    def create_reading_drill(
        self,
        days: int = 1,
        count: int = 5,
        user_id: int | None = None,
    ) -> ReadingDrill | None:
        """Return a reading drill built from missed, due, then weak cards."""
        with self.anki.open("practice_create_reading_drill") as access:
            access.sync_policy.ensure_fresh_progress()
            cards = self._reading_cards_without_sync(
                access.repository,
                days=max(1, days),
                count=max(1, count),
            )
        if not cards:
            return None
        return self.reading_provider.generate(tuple(cards), user_id=user_id)

    def create_audio_passage_drill(
        self,
        days: int = 1,
        count: int = 5,
        user_id: int | None = None,
    ) -> ReadingDrill | None:
        """Return an audio comprehension drill built from card example passages."""
        return self.create_reading_drill(days=days, count=count, user_id=user_id)

    def grade_reading_answers(self, drill: ReadingDrill, answers: tuple[str, ...]) -> ReadingGrade:
        """Return feedback for a completed reading drill."""
        return self.reading_provider.grade(drill, answers)

    def _reading_cards_without_sync(
        self,
        repository: PracticeCardRepository,
        days: int,
        count: int,
    ) -> list[PracticeCard]:
        cards: list[PracticeCard] = []
        _extend_unique(
            cards,
            cards_with_examples(
                self._missed_cards_without_sync(
                    repository,
                    days=days,
                    limit=50,
                )
            ),
            count,
        )
        if len(cards) < count:
            _extend_unique(
                cards,
                cards_with_examples(
                    self._due_cards_without_sync(repository, limit=50)
                ),
                count,
            )
        if len(cards) < count:
            _extend_unique(
                cards,
                cards_with_examples(
                    item.card
                    for item in self._weak_cards_without_sync(
                        repository,
                        limit=50,
                    )
                ),
                count,
            )
        return cards

    def create_writing_drill(self, days: int = 1, count: int = 5) -> WritingDrill | None:
        """Return a sentence-writing drill from missed, due, then weak cards."""
        with self.anki.open("practice_create_writing_drill") as access:
            access.sync_policy.ensure_fresh_progress()
            cards = self._study_cards_without_sync(
                access.repository,
                days=max(1, days),
                count=max(1, count),
            )
        if not cards:
            return None
        return self.writing_provider.generate(tuple(cards))

    def grade_writing_answer(self, drill: WritingDrill, answer: str) -> WritingGrade:
        """Return feedback for a completed writing drill."""
        return self.writing_provider.grade(drill, answer)

    def writing_progress_report(self, user_id: int, days: int = 30) -> WritingProgressReport:
        """Return structured writing-skill progress for one Discord user."""
        return self.activity_log.writing_progress_report(user_id, days=max(1, min(days, 365)))

    def _study_cards_without_sync(
        self,
        repository: PracticeCardRepository,
        days: int,
        count: int,
    ) -> list[PracticeCard]:
        cards: list[PracticeCard] = []
        _extend_unique(
            cards,
            self._missed_cards_without_sync(
                repository,
                days=days,
                limit=50,
            ),
            count,
        )
        if len(cards) < count:
            _extend_unique(
                cards,
                self._due_cards_without_sync(repository, limit=50),
                count,
            )
        if len(cards) < count:
            _extend_unique(
                cards,
                (
                    item.card
                    for item in self._weak_cards_without_sync(
                        repository,
                        limit=50,
                    )
                ),
                count,
            )
        return cards

    def grade_quiz_answer(self, attempt: QuizAttempt) -> QuizResult:
        """Return whether a quiz answer matches an accepted card form."""
        return grade_quiz_attempt(attempt)

    def due_cards(self, limit: int = 10) -> list[PracticeCard]:
        """Return cards Anki currently reports as due."""
        with self.anki.open("practice_due_cards") as access:
            access.sync_policy.ensure_fresh_progress()
            return self._due_cards_without_sync(access.repository, limit)

    def _due_cards_without_sync(
        self,
        repository: PracticeCardRepository,
        limit: int = 10,
    ) -> list[PracticeCard]:
        """Return due cards without running the sync preflight."""
        return [
            card
            for card, _progress in repository.get_due_cards(limit=limit)
        ]

    def missed_cards(self, days: int = 1, limit: int = 10) -> list[PracticeCard]:
        """Return cards answered Again in the recent Anki window."""
        with self.anki.open("practice_missed_cards") as access:
            access.sync_policy.ensure_fresh_progress()
            return self._missed_cards_without_sync(
                access.repository,
                days,
                limit,
            )

    def _missed_cards_without_sync(
        self,
        repository: PracticeCardRepository,
        days: int = 1,
        limit: int = 10,
    ) -> list[PracticeCard]:
        """Return missed cards without running the sync preflight."""
        return [
            card
            for card, _progress in repository.get_missed_cards(
                days=days,
                limit=limit,
            )
        ]

    def weak_cards(self, limit: int = 10) -> list[WeakPracticeCard]:
        """Return weak cards ranked by practice weakness score."""
        with self.anki.open("practice_weak_cards") as access:
            access.sync_policy.ensure_fresh_progress()
            return self._weak_cards_without_sync(access.repository, limit)

    def prefetch_candidates(
        self,
        *,
        days: int = 1,
        limit: int = 10,
    ) -> list[PracticeCard]:
        """Return unique missed and weak cards within one fresh Anki session."""

        with self.anki.open("practice_prefetch_candidates") as access:
            access.sync_policy.ensure_fresh_progress()
            cards = self._missed_cards_without_sync(
                access.repository,
                days=days,
                limit=limit,
            )
            if len(cards) < limit:
                cards.extend(
                    item.card
                    for item in self._weak_cards_without_sync(
                        access.repository,
                        limit=limit,
                    )
                )
            return _unique_cards(cards)[:limit]

    def _weak_cards_without_sync(
        self,
        repository: PracticeCardRepository,
        limit: int = 10,
    ) -> list[WeakPracticeCard]:
        """Return weak cards without running the sync preflight."""
        weak_cards = [
            score_weak_card(card, progress)
            for card, progress in repository.get_candidate_weak_cards(limit=50)
        ]
        weak_cards.sort(key=lambda item: item.score, reverse=True)
        return weak_cards[:limit]


def _extend_unique(
    target: list[PracticeCard],
    candidates: Iterable[PracticeCard],
    limit: int,
) -> None:
    seen = {card.note_id for card in target}
    for card in candidates:
        if card.note_id in seen:
            continue
        seen.add(card.note_id)
        target.append(card)
        if len(target) >= limit:
            return


def _unique_cards(cards: Iterable[PracticeCard]) -> list[PracticeCard]:
    unique: list[PracticeCard] = []
    _extend_unique(unique, cards, 2**31 - 1)
    return unique
