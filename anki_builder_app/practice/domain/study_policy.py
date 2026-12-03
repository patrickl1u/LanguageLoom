"""Pure study planning and weak-card scoring policy."""

from __future__ import annotations

from collections.abc import Iterable

from .models import PracticeCard, CardProgress, PracticePlan, WeakPracticeCard


def build_daily_plan(due_count: int, missed_count: int, weak_count: int) -> PracticePlan:
    """Return a recommended study plan from aggregate card counts."""
    recommendations: list[str] = []
    if due_count:
        recommendations.append(f"把 Anki 到期卡片纳入练习：{due_count} 张。")
    if missed_count:
        recommendations.append("做近期错题填空，优先修复今天答错的卡片。")
        recommendations.append("做造句练习，把薄弱词转成主动输出。")
    if weak_count:
        recommendations.append("做薄弱卡片填空，检查回忆是否稳定。")
    if missed_count or weak_count:
        recommendations.append("最后做听力短文理解，巩固语境和听辨。")
    if not recommendations:
        recommendations.append("今天没有紧急卡片；可以做一组轻量阅读，或直接收工。")
    return PracticePlan(
        due_count=due_count,
        missed_count=missed_count,
        weak_count=weak_count,
        recommendations=tuple(recommendations),
        reason=_daily_plan_reason(due_count, missed_count, weak_count),
    )


def score_weak_card(card: PracticeCard, progress: tuple[CardProgress, ...]) -> WeakPracticeCard:
    """Return a weak-card score and reason list from Anki progress signals."""
    score = 0
    reasons: list[str] = []
    if any(item.failed_today for item in progress):
        score += 50
        reasons.append("今天答错")
    if any(item.failed_recently for item in progress):
        score += 30
        reasons.append("近期答错")
    max_lapses = max((item.lapses for item in progress), default=0)
    if max_lapses:
        score += min(max_lapses * 10, 50)
        reasons.append(f"遗忘 {max_lapses} 次")
    if any(item.is_due for item in progress):
        score += 20
        reasons.append("已经到期")
    if any(item.interval <= 3 and item.reps >= 3 for item in progress):
        score += 15
        reasons.append("多次复习后间隔仍短")
    if "leech" in card.fields.get("Tags", "").casefold():
        score += 25
        reasons.append("leech 标记")
    return WeakPracticeCard(card=card, progress=progress, score=score, reasons=tuple(reasons))


def cards_with_examples(cards: Iterable[PracticeCard]) -> list[PracticeCard]:
    """Return only cards that have an example sentence."""
    return [card for card in cards if card.example_text.strip()]


def unique_cards(cards: Iterable[PracticeCard]) -> list[PracticeCard]:
    """Return cards deduplicated by note ID while preserving order."""
    out: list[PracticeCard] = []
    seen: set[int] = set()
    for card in cards:
        if card.note_id in seen:
            continue
        seen.add(card.note_id)
        out.append(card)
    return out


def _daily_plan_reason(due_count: int, missed_count: int, weak_count: int) -> str:
    if due_count:
        return "有到期卡片可纳入今天的练习。"
    if missed_count:
        return "近期错题最值得优先修复。"
    if weak_count:
        return "目前没有到期复习，但还有薄弱卡片可以巩固。"
    return "没有发现到期、错题或薄弱卡片。"
