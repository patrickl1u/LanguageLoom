"""Linked Study uses the original deck and one native review per reveal."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from tests.integration.test_sync_addon_jobs import _load_sync_addon


@unittest.skipUnless(find_spec("anki"), "requires the native Anki sync fixture")
class LinkedStudyTests(unittest.TestCase):
    def test_parent_deck_media_and_rating_survive_profile_reload(self):
        from anki.collection import Collection

        _, addon = _load_sync_addon()
        with TemporaryDirectory() as temp:
            path = str(Path(temp) / "collection.anki2")
            window = SimpleNamespace(col=Collection(path), pm=SimpleNamespace(name="first"))
            try:
                col = window.col
                parent = col.decks.id("Vocabulary")
                child = col.decks.id("Vocabulary::Japanese")
                note = col.new_note(col.models.by_name("Basic"))
                note["Front"] = "挨拶"
                note["Back"] = "Greeting [sound:greeting.mp3]"
                col.add_note(note, child)
                card_id = note.card_ids()[0]
                col.media.write_data("greeting.mp3", b"test recording")

                def study(**kwargs):
                    return addon.ankiBuilderStudyDeck(SimpleNamespace(window=lambda: window), parent, **kwargs)

                self.assertEqual("missing", addon.ankiBuilderStudyDeck(
                    SimpleNamespace(window=lambda: window), 12345, "first")["state"])
                card = study(account="first")
                self.assertIn("挨拶", card["front"])
                self.assertNotIn("back", card)
                token = card["token"]
                self.assertEqual("changed", study(account="second", token=token)["state"])
                self.assertEqual("changed", study(account="first", token=token, rating=3)["state"])
                self.assertEqual("missing", study(account="first", token=token, media="greeting.mp3")["state"])
                col.close()
                window.col = Collection(path)
                back = study(account="first", token=token)
                self.assertIn("Greeting", back["back"])
                self.assertEqual(4, len(back["intervals"]))
                self.assertEqual(["greeting.mp3"], back["audio"]["a"])
                self.assertEqual("dGVzdCByZWNvcmRpbmc=", study(account="first", token=token, media="greeting.mp3")["data"])
                self.assertTrue(study(account="first", token=token, rating=3, checkRating=True)["can_rate"])
                self.assertEqual(0, window.col.get_card(card_id).reps)
                self.assertTrue(study(account="first", token=token, rating=3)["saved"])
                self.assertEqual("changed", study(account="first", token=token, rating=3)["state"])
                self.assertEqual(1, window.col.get_card(card_id).reps)
                self.assertEqual(1, window.col.db.scalar("select count(*) from revlog where cid=?", card_id))
            finally:
                window.col.close()
