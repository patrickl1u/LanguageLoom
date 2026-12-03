"""Exercise scheduler persistence with the optional real Anki library."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class LocalCollectionTests(unittest.TestCase):
    def setUp(self) -> None:
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection

        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.service = LocalCollection(Path(self.directory.name))
        self.service.open()
        self.addCleanup(self.service.close)
        self.deck_id = next(d["id"] for d in self.service.decks() if d["name"] == "Local sample")

    def test_reveal_does_not_rate_and_answer_persists_exactly_once(self) -> None:
        from anki.collection import Collection

        first = self.service.next_card(self.deck_id)
        self.assertNotIn("back", first)
        self.assertEqual(first["token"], self.service.next_card(self.deck_id)["token"])
        with self.assertRaisesRegex(ValueError, "Show the answer"):
            self.service.answer(first["token"], 3)
        revealed = self.service.reveal(first["token"])
        self.assertIn("back", revealed)
        self.assertEqual(4, len(revealed["intervals"]))
        self.assertEqual([], self.service.collection.find_cards("rated:1"))
        self.service.answer(first["token"], 3)
        with self.assertRaisesRegex(ValueError, "already rated"):
            self.service.answer(first["token"], 3)
        self.service.close()
        collection = Collection(str(Path(self.directory.name) / "collection.anki2"))
        try:
            reviewed = collection.find_cards("rated:1")
            self.assertEqual(1, len(reviewed))
            self.assertEqual(1, collection.get_card(reviewed[0]).reps)
        finally:
            collection.close()

    def test_switching_decks_invalidates_previous_review(self) -> None:
        card = self.service.next_card(self.deck_id)
        decks = self.service.create_deck("Empty rehearsal")
        empty = next(d for d in decks if d["name"] == "Empty rehearsal")
        self.assertTrue(self.service.next_card(empty["id"])["finished"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.service.reveal(card["token"])

    def test_reopen_preserves_decks_without_reseeding(self) -> None:
        self.service.create_deck("My deck")
        self.service.close()
        self.service.open()
        decks = self.service.decks()
        self.assertIn("My deck", [deck["name"] for deck in decks])
        self.assertEqual(3, sum(deck["cards"] for deck in decks))

    def test_deck_totals_include_nested_cards_once(self) -> None:
        col = self.service.collection
        model = col.models.by_name("Basic")
        for deck_name, front in (("Parent", "First"), ("Parent::Child::Grandchild", "Second"), ("Parenthetical", "Third")):
            note = col.new_note(model)
            note["Front"], note["Back"] = front, "Answer"
            col.add_note(note, col.decks.id(deck_name))

        counts = {deck["name"]: deck["cards"] for deck in self.service.decks()}
        self.assertEqual(2, counts["Parent"])
        self.assertEqual(1, counts["Parent::Child"])
        self.assertEqual(1, counts["Parent::Child::Grandchild"])
        self.assertEqual(1, counts["Parenthetical"])

    def test_filtered_lesson_cards_count_once_in_the_parent(self) -> None:
        self.service.prepare_lesson("greetings.courtesy", "wuu", cumulative=False)
        lesson = self.service.study_lesson("greetings.courtesy", "wuu", cumulative=False)
        decks = self.service.decks()
        parent = next(deck for deck in decks if deck["name"] == "Language Lab")
        guided = next(deck for deck in decks if deck["id"] == lesson["deck_id"])
        self.assertEqual(4, guided["cards"])
        self.assertEqual(4, parent["cards"])

    def test_refuses_an_unowned_collection(self) -> None:
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection

        with TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "collection.anki2").write_bytes(b"do not open")
            with self.assertRaisesRegex(ValueError, "existing Anki collection"):
                LocalCollection(path).open()
            self.assertEqual(b"do not open", (path / "collection.anki2").read_bytes())
