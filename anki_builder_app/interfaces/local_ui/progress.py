"""Read-only analytics over Anki cards and review events; no inferred proficiency."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from anki.collection import Collection

from .browser import plain_text, scoped_ids


DEMO_TAG = "anki-builder-demo"
# Recognize pre-export demo notes in their original sample decks.
DEMO_SEARCH = (
    f"tag:{DEMO_TAG} OR (tag:*-demo (deck:Demo::Everyday OR deck:Demo::Travel))"
)


def progress(col: Collection, deck_id: str, days: int, now: datetime) -> dict[str, Any]:
    if days not in (7, 30, 90):
        raise ValueError("Choose a 7, 30 or 90 day window.")
    ids = set(scoped_ids(col, deck_id))
    now = now.astimezone(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=days - 1)
    activity: dict[str, dict[str, Any]] = {(start + timedelta(days=i)).date().isoformat(): {
        "date": (start + timedelta(days=i)).date().isoformat(), "reviews": 0, "milliseconds": 0,
    } for i in range(days)}
    # Keep this schema read at the version-pinned adapter boundary; writes use Anki APIs.
    events = [event for event in col.db.all(
        "SELECT id,cid,ease,time,type FROM revlog WHERE id >= ? AND id <= ? "
        "AND ease BETWEEN 1 AND 4 AND type IN (0,1,2,3)",
        int(start.timestamp() * 1000), int(now.timestamp() * 1000),
    ) if event[1] in ids]
    ratings = [0, 0, 0, 0]
    today_reviews = 0
    recent_again: dict[int, int] = {}
    review_passes = review_attempts = 0
    for event_id, cid, ease, milliseconds, kind in events:
        day = datetime.fromtimestamp(event_id / 1000, timezone.utc).date().isoformat()
        activity[day]["reviews"] += 1
        activity[day]["milliseconds"] += milliseconds
        ratings[ease - 1] += 1
        today_reviews += day == midnight.date().isoformat()
        if ease == 1:
            recent_again[cid] = recent_again.get(cid, 0) + 1
        if kind == 1:
            review_attempts += 1
            review_passes += ease > 1
    distribution = {"New": 0, "Learning": 0, "1-6 days": 0, "7-20 days": 0,
                    "21-89 days": 0, "90+ days": 0}
    suspended = buried = 0
    forecast = [0] * 7
    attention: list[dict[str, Any]] = []
    today = col.sched.today
    demo_cards = set(col.find_cards(DEMO_SEARCH))
    for card_id in sorted(ids):
        card = col.get_card(card_id)
        suspended += card.queue == -1
        buried += card.queue < -1
        bucket = "New" if card.type == 0 else "Learning" if card.type in (1, 3) else (
            "1-6 days" if card.ivl < 7 else "7-20 days" if card.ivl < 21 else
            "21-89 days" if card.ivl < 90 else "90+ days")
        distribution[bucket] += 1
        if card.queue == 2 and card.due - today < 7:
            forecast[max(0, card.due - today)] += 1
        again = recent_again.get(card_id, 0)
        if again or card.lapses:
            attention.append({"id": str(card_id), "front": plain_text(card.note().fields[0])[:100],
                              "again": again, "lapses": card.lapses, "reviews": card.reps})
    attention.sort(key=lambda item: (-int(item["again"]), -int(item["lapses"]), item["id"]))
    return {
        "days": days, "timezone": "UTC", "total_cards": len(ids), "suspended": suspended,
        "buried": buried, "due": len(ids.intersection(col.find_cards("is:due"))),
        "reviews": len(events), "today_reviews": today_reviews,
        "studied_cards": len({event[1] for event in events}),
        "minutes": round(sum(event[3] for event in events) / 60000, 2),
        "active_days": sum(day["reviews"] > 0 for day in activity.values()),
        "review_pass_rate": round(100 * review_passes / review_attempts, 1) if review_attempts else None,
        "review_attempts": review_attempts, "ratings": ratings,
        "activity": list(activity.values()), "distribution": distribution,
        "forecast": forecast, "attention": attention[:8],
        "demo_reviews": sum(event[1] in demo_cards for event in events),
    }
