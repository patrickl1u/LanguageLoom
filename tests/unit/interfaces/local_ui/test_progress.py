"""Validate analytics against persisted native answers and controlled UTC windows."""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class ProgressTests(unittest.TestCase):
    def test_pass_rate_uses_ordinary_review_answers_and_excludes_learning(self) -> None:
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from anki.scheduler.v3 import CardAnswer
        from anki.decks import DeckId

        with TemporaryDirectory() as directory:
            service = LocalCollection(Path(directory))
            service.open()
            try:
                col = service.collection
                deck = next(d for d in service.decks() if d["name"] == "Local sample")
                col.decks.select(DeckId(int(deck["id"])))
                for queued in list(col.sched.get_queued_cards(fetch_limit=3).cards)[:2]:
                    card = col.get_card(queued.card.id)
                    card.start_timer()
                    col.sched.answer_card(col.sched.build_answer(
                        card=card, states=queued.states, rating=CardAnswer.EASY,
                    ))
                    card = col.get_card(card.id)
                    card.due = col.sched.today
                    col.update_card(card)
                options = service.deck_options(deck["id"])
                service.save_deck_options(deck["id"], options["token"], 0, 200)
                queued_reviews = [queued for queued in col.sched.get_queued_cards(fetch_limit=10).cards
                                  if queued.card.ctype == 2]
                self.assertEqual(2, len(queued_reviews))
                for queued, rating in zip(queued_reviews, (CardAnswer.HARD, CardAnswer.AGAIN), strict=True):
                    card = col.get_card(queued.card.id)
                    card.start_timer()
                    col.sched.answer_card(col.sched.build_answer(card=card, states=queued.states, rating=rating))
                from anki_builder_app.interfaces.local_ui.progress import progress
                report = progress(col, "", 7, datetime.now(timezone.utc) + timedelta(seconds=1))
                self.assertEqual(4, report["reviews"])
                self.assertEqual(2, report["review_attempts"])
                self.assertEqual(50, report["review_pass_rate"])
            finally:
                service.close()

    def test_saved_events_and_window_boundaries_are_counted_without_preview_side_effects(self) -> None:
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from anki_builder_app.interfaces.local_ui.progress import progress
        from anki.scheduler.v3 import CardAnswer
        from anki.decks import DeckId

        now = datetime(2026, 10, 18, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as directory:
            service = LocalCollection(Path(directory))
            service.open()
            try:
                col = service.collection
                deck = next(d for d in service.decks() if d["name"] == "Local sample")
                col.decks.select(DeckId(int(deck["id"])))
                empty = progress(col, deck["id"], 7, now)
                self.assertEqual((0, 0, None), (empty["reviews"], empty["studied_cards"], empty["review_pass_rate"]))
                for day, rating in ((now - timedelta(days=7), CardAnswer.AGAIN),
                                    (now - timedelta(days=1), CardAnswer.GOOD),
                                    (now, CardAnswer.EASY)):
                    queued = col.sched.get_queued_cards().cards[0]
                    card = col.get_card(queued.card.id)
                    card.start_timer()
                    answer = col.sched.build_answer(card=card, states=queued.states, rating=rating)
                    answer.answered_at_millis = int(day.timestamp() * 1000)
                    answer.milliseconds_taken = 30000
                    col.sched.answer_card(answer)
                report = progress(col, deck["id"], 7, now + timedelta(seconds=1))
                self.assertEqual(2, report["reviews"])
                self.assertEqual(1, report["minutes"])
                self.assertEqual(2, report["active_days"])
                self.assertEqual(1, report["today_reviews"])
                self.assertEqual([0, 0, 1, 1], report["ratings"])
                self.assertEqual(1, report["activity"][-2]["reviews"])
                self.assertEqual(1, report["activity"][-1]["reviews"])
                self.assertIsNone(report["review_pass_rate"])
                card = service.browse("", "", "all", "front", 1)["items"][0]
                service.card_detail(card["id"])
                self.assertEqual(report, progress(col, deck["id"], 7, now + timedelta(seconds=1)))
            finally:
                service.close()

    def test_progress_follows_current_deck_membership_and_labels_synthetic_reviews(self) -> None:
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from anki_builder_app.interfaces.local_ui.progress import progress

        with TemporaryDirectory() as directory:
            service = LocalCollection(Path(directory))
            service.open()
            try:
                service.add_demo()
                # Anki may advance adjacent revlog IDs to keep millisecond timestamps unique.
                now = datetime.now(timezone.utc) + timedelta(seconds=1)
                report = progress(service.collection, "", 30, now)
                self.assertEqual((8, 8), (report["reviews"], report["demo_reviews"]))
                self.assertEqual(21, sum(report["distribution"].values()))
                self.assertEqual(7, len(report["forecast"]))
                original = next(d for d in service.decks() if d["name"] == "Local sample")
                self.assertEqual(0, progress(service.collection, original["id"], 30, now)["reviews"])
            finally:
                service.close()
