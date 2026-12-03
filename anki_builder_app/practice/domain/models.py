"""Dataclasses used by Discord practice exercises."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PracticeCard:
    """Normalized Anki card data used by practice features."""

    note_id: int
    note_key: str
    traditional: str
    simplified: str
    pos: str
    pinyin: str
    definition_html: str
    definition_text: str
    example_html: str
    example_text: str
    alt_forms: tuple[str, ...]
    fields: dict[str, str]

    @property
    def answer_forms(self) -> tuple[str, ...]:
        """Return accepted answer forms for quiz grading."""
        values = [self.traditional, self.simplified, *self.alt_forms]
        out: list[str] = []
        seen: set[str] = set()
        for value in values:
            cleaned = value.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return tuple(out)


@dataclass(frozen=True)
class CardProgress:
    """Anki scheduler/review state for one card template."""

    card_id: int
    note_id: int
    queue: int
    card_type: int
    due: int
    interval: int
    factor: int
    reps: int
    lapses: int
    failed_recently: bool = False
    failed_today: bool = False

    @property
    def is_due(self) -> bool:
        """Return whether Anki reports this card as due/learning."""
        return self.queue in {1, 2, 3}


@dataclass(frozen=True)
class WeakPracticeCard:
    """Practice card plus its aggregated weakness score."""

    card: PracticeCard
    progress: tuple[CardProgress, ...]
    score: int
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class QuizPrompt:
    """A fill-in-the-blank quiz generated from a card example."""

    card: PracticeCard
    prompt_text: str
    answer_forms: tuple[str, ...]
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class QuizAttempt:
    """A user's answer to a quiz prompt."""

    prompt: QuizPrompt
    answer: str


@dataclass(frozen=True)
class QuizResult:
    """The graded result for a quiz attempt."""

    correct: bool
    normalized_answer: str
    expected_answers: tuple[str, ...]
    original_sentence: str
    selected_choice: str = ""


@dataclass(frozen=True)
class ReadingQuestion:
    """One reading comprehension question and expected answer."""

    question: str
    answer: str


@dataclass(frozen=True)
class ReadingDrill:
    """A generated reading passage and comprehension questions."""

    cards: tuple[PracticeCard, ...]
    passage: str
    questions: tuple[ReadingQuestion, ...]
    passage_id: int | None = None


@dataclass(frozen=True)
class ReadingGradeItem:
    """LLM grading result for one reading answer."""

    question_num: int
    correct: bool
    feedback: str


@dataclass(frozen=True)
class ReadingGrade:
    """Overall reading drill grading result."""

    results: tuple[ReadingGradeItem, ...]
    score: float
    overall_feedback: str


@dataclass(frozen=True)
class WritingDrill:
    """A sentence-writing drill for selected Anki cards."""

    cards: tuple[PracticeCard, ...]
    prompt_text: str


@dataclass(frozen=True)
class WritingGradeItem:
    """LLM grading result for one writing-drill word."""

    word: str
    sentence_found: bool
    correct: bool
    feedback: str


@dataclass(frozen=True)
class WritingGrade:
    """Overall writing drill grading result."""

    results: tuple[WritingGradeItem, ...]
    score: float
    overall_feedback: str


@dataclass(frozen=True)
class PracticePlan:
    """Recommended practice plan for the current Anki state."""

    due_count: int
    missed_count: int
    weak_count: int
    recommendations: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class PassageDraft:
    """A passage candidate ready to store in the practice passage cache."""

    user_id: int
    card: PracticeCard
    source: str
    ref: str
    passage: str
    anchor_sentence: str
    questions_json: str = ""


@dataclass(frozen=True)
class PracticePassage:
    """A cached corpus passage prepared for reading or audio drills."""

    id: int
    user_id: int
    note_id: int
    word: str
    pos: str
    definition_hash: str
    source: str
    ref: str
    passage: str
    anchor_sentence: str
    questions_json: str
    status: str
    created_at: str
    used_at: str = ""
