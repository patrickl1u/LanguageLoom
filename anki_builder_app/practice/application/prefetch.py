"""Background prefetching for practice reading/audio passages."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable

from anki_builder_app.practice.application.ports import PracticePassageCache, ReadingContextProvider
from anki_builder_app.practice.domain.models import PracticeCard, PassageDraft

from .reading import generate_questions_json
from .service import PracticeService


@dataclass(frozen=True)
class PassagePrefetchResult:
    """Summary of one passage prefetch run."""

    scanned_cards: int
    inserted_passages: int
    generated_questions: int
    question_failures: int
    ready_passages: int


class PracticePassagePrefetcher:
    """Prepare varied corpus passages before the user starts drills."""

    def __init__(
        self,
        service: PracticeService,
        cache: PracticePassageCache,
        context_provider: ReadingContextProvider,
        *,
        persona_prompt: str = "",
    ) -> None:
        self.service = service
        self.cache = cache
        self.context_provider = context_provider
        self.persona_prompt = persona_prompt

    def prefetch_for_user(
        self,
        user_id: int,
        *,
        card_limit: int = 10,
        passages_per_card: int = 3,
        days: int = 1,
        generate_questions: bool = False,
        stop_requested: Callable[[], bool] | None = None,
    ) -> PassagePrefetchResult:
        """Prefetch passages for missed and weak cards."""
        cards = [] if stop_requested and stop_requested() else self._prefetch_cards(days=days, limit=max(1, card_limit))
        inserted = 0
        questions = 0
        question_failures = 0
        for card in cards:
            if stop_requested and stop_requested():
                break
            card_inserted, card_questions, card_question_failures = self._prefetch_card(
                user_id,
                card,
                max(1, passages_per_card),
                generate_questions,
                stop_requested,
            )
            inserted += card_inserted
            questions += card_questions
            question_failures += card_question_failures
        return PassagePrefetchResult(
            scanned_cards=len(cards),
            inserted_passages=inserted,
            generated_questions=questions,
            question_failures=question_failures,
            ready_passages=self.cache.ready_count_for_user(user_id),
        )

    def _prefetch_cards(self, days: int, limit: int) -> list[PracticeCard]:
        return self.service.prefetch_candidates(days=days, limit=limit)

    def _prefetch_card(
        self,
        user_id: int,
        card: PracticeCard,
        limit: int,
        should_generate_questions: bool,
        stop_requested: Callable[[], bool] | None = None,
    ) -> tuple[int, int, int]:
        inserted = 0
        generated_questions = 0
        question_failures = 0
        for source, ref, anchor, passage in self.context_provider.contexts_for_card(card, limit=limit):
            if stop_requested and stop_requested():
                break
            draft = PassageDraft(
                user_id=user_id,
                card=card,
                source=source,
                ref=ref,
                passage=passage,
                anchor_sentence=anchor,
            )
            if self.cache.insert_ready(draft):
                inserted += 1
                if stop_requested and stop_requested():
                    break
                attached, failed = self._attach_questions(user_id, card, source, ref, passage, should_generate_questions)
                if attached:
                    generated_questions += 1
                if failed:
                    question_failures += 1
                continue
            if stop_requested and stop_requested():
                break
            attached, failed = self._attach_questions(user_id, card, source, ref, passage, should_generate_questions)
            if attached:
                generated_questions += 1
            if failed:
                question_failures += 1
        return inserted, generated_questions, question_failures

    def _attach_questions(
        self,
        user_id: int,
        card: PracticeCard,
        source: str,
        ref: str,
        passage: str,
        enabled: bool,
    ) -> tuple[bool, bool]:
        if not enabled:
            return False, False
        try:
            questions_json = generate_questions_json(
                self.service.llm_provider,
                (card,),
                passage,
                persona_prompt=self.persona_prompt,
            )
        except Exception:
            return False, True
        return self.cache.update_questions(user_id, card.note_id, source, ref, questions_json), False
