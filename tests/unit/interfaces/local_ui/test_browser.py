"""Protect note/card semantics, stale writes and native undo with real Anki."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class BrowserTests(unittest.TestCase):
    def setUp(self) -> None:
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.service = LocalCollection(Path(directory.name))
        self.service.open()
        self.addCleanup(self.service.close)
        self.col = self.service.collection
        self.deck = next(d for d in self.service.decks() if d["name"] == "Local sample")

    def _reverse_note(self) -> list[dict]:
        self.service.add_note(self.deck["id"], "Basic (and reversed card)",
                              {"Front": "Sibling front", "Back": "Sibling back"}, ["siblings"])
        return self.service.browse("", "tag:siblings", "all", "front", 1)["items"]

    def test_preview_and_edit_preserve_card_identity_schedule_and_history(self) -> None:
        current = self.service.next_card(self.deck["id"])
        self.service.reveal(current["token"])
        self.service.answer(current["token"], 3)
        card_id = self.col.find_cards("rated:1")[0]
        before = self.col.get_card(card_id)
        snapshot = (before.id, before.due, before.ivl, before.reps, before.lapses)
        history = self.col.db.all("SELECT * FROM revlog")
        item = self.service.card_detail(str(card_id))
        self.assertIn("front_html", item)
        self.assertEqual(history, self.col.db.all("SELECT * FROM revlog"))
        draft = self.service.preview_note(str(card_id), item["token"],
                                           {"Front": "Draft front", "Back": "Draft back"}, [])
        self.assertIn("Draft front", draft["front_html"])
        self.assertNotEqual("Draft front", self.service.card_detail(str(card_id))["fields"]["Front"])
        self.assertEqual(history, self.col.db.all("SELECT * FROM revlog"))
        saved = self.service.save_note(str(card_id), item["token"],
                                       {"Front": "Edited front", "Back": "Edited back"}, ["edited"])
        after = self.col.get_card(card_id)
        self.assertEqual(snapshot, (after.id, after.due, after.ivl, after.reps, after.lapses))
        self.assertEqual(history, self.col.db.all("SELECT * FROM revlog"))
        self.assertEqual("Edited front", saved["fields"]["Front"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.service.save_note(str(card_id), item["token"], item["fields"], [])
        destination = self.col.decks.id("Reviewed destination")
        self.service.move_cards({saved["id"]: saved["token"]}, str(destination))
        moved = self.col.get_card(card_id)
        self.assertEqual(snapshot, (moved.id, moved.due, moved.ivl, moved.reps, moved.lapses))
        self.assertEqual(history, self.col.db.all("SELECT * FROM revlog"))

    def test_move_only_selected_card_and_delete_whole_note_across_decks_then_undo(self) -> None:
        cards = self._reverse_note()
        destination = self.col.decks.id("Another deck")
        self.service.move_cards({cards[0]["id"]: cards[0]["token"]}, str(destination))
        self.assertEqual(str(destination), self.service.card_detail(cards[0]["id"])["deck_id"])
        self.assertEqual(self.deck["id"], self.service.card_detail(cards[1]["id"])["deck_id"])
        refreshed = self.service.card_detail(cards[0]["id"])
        selection = {refreshed["id"]: refreshed["token"]}
        impact = self.service.deletion_preview(selection)
        self.assertEqual((1, 2), (impact["notes"], impact["cards"]))
        self.assertEqual(["Another deck", "Local sample"], impact["decks"])
        with self.assertRaisesRegex(ValueError, "Review"):
            self.service.delete_notes(selection, [])
        self.service.delete_notes(selection, impact["note_ids"])
        self.assertEqual([], self.col.find_cards("tag:siblings"))
        self.service.undo(self.service.undo_status()["step"])
        self.assertEqual({card["id"] for card in cards},
                         {str(cid) for cid in self.col.find_cards("tag:siblings")})

    def test_stale_bulk_move_does_not_move_any_card(self) -> None:
        cards = self.service.browse("", "", "all", "front", 1)["items"]
        selected = {card["id"]: card["token"] for card in cards}
        item = self.service.card_detail(cards[-1]["id"])
        self.service.save_note(item["id"], item["token"], {**item["fields"], "Back": "Changed"}, [])
        destination = self.col.decks.id("Destination")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.service.move_cards(selected, str(destination))
        self.assertEqual([], self.col.find_cards(f"did:{destination}"))

    def test_search_cannot_escape_selected_deck_and_state_filters_work(self) -> None:
        other = self.col.decks.id("Other")
        self.service.add_note(str(other), "Basic", {"Front": "Elsewhere", "Back": "Hidden"}, [])
        results = self.service.browse(self.deck["id"], "Elsewhere OR deck:Other", "all", "front", 1)
        self.assertEqual(0, results["total"])
        card = self.service.browse(self.deck["id"], "", "all", "front", 1)["items"][0]
        self.service.suspend_cards({card["id"]: card["token"]}, True)
        results = self.service.browse(self.deck["id"], "", "suspended", "front", 1)
        self.assertEqual([card["id"]], [item["id"] for item in results["items"]])

    def test_demo_is_separate_idempotent_and_can_be_undone(self) -> None:
        original = set(self.col.find_cards(""))
        result = self.service.add_demo()
        self.assertEqual((12, 18, 8), (result["notes"], result["cards"], result["reviews"]))
        self.assertEqual(21, len(self.col.find_cards("")))
        parent = next(deck for deck in self.service.decks() if deck["name"] == "Demo")
        self.assertEqual(18, parent["cards"])
        self.assertEqual(18, self.service.browse(parent["id"], "", "all", "front", 1)["total"])
        analytics = self.service.progress(parent["id"], 30)
        self.assertEqual(8, analytics["reviews"])
        self.assertEqual(8, analytics["demo_reviews"])
        self.assertFalse(self.service.add_demo()["created"])
        self.service.undo(self.service.undo_status()["step"])
        self.assertEqual(original, set(self.col.find_cards("")))
        self.assertEqual([], self.col.find_cards("tag:anki-builder-demo"))
