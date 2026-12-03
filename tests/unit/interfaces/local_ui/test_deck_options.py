"""Deck limits must not change other decks' shared presets or reset schedules."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class DeckOptionsTests(unittest.TestCase):
    def test_save_copies_shared_preset_and_is_native_undoable(self) -> None:
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection

        with TemporaryDirectory() as directory:
            service = LocalCollection(Path(directory))
            service.open()
            try:
                deck = next(d for d in service.decks() if d["name"] == "Local sample")
                original = service.deck_options(deck["id"])
                service.save_deck_options(deck["id"], original["token"], 5, 50)
                self.assertEqual(5, service.deck_options(deck["id"])["new_per_day"])
                self.assertEqual(20, service.deck_options("1")["new_per_day"])
                with self.assertRaisesRegex(ValueError, "changed"):
                    service.save_deck_options(deck["id"], original["token"], 9, 90)
                service.undo(service.undo_status()["step"])
                self.assertEqual(20, service.deck_options(deck["id"])["new_per_day"])
            finally:
                service.close()
