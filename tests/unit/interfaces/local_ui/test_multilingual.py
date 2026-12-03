"""Multilingual siblings and deck expansion through the real Anki engine."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class MultilingualTests(unittest.TestCase):
    def setUp(self):
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.service = LocalCollection(Path(self.directory.name))
        self.service.open()
        self.addCleanup(self.service.close)

    def create(self, name="Everyday", sample="everyday", languages=None):
        result = self.service.create_language_set(name, sample, languages or ["es", "en", "zh", "ja"])
        return next(item for item in self.service.language_sets()["sets"] if item["id"] == result["id"])

    def snapshot(self):
        col = self.service.collection
        return {cid: tuple(col.db.first(
            "select nid, did, ord, type, queue, due, ivl, reps, lapses, data from cards where id = ?", cid
        )) for cid in col.find_cards("")}

    def review_spanish(self, group):
        item = self.service.next_card(group["languages"][0]["deck_id"])
        self.service.reveal(item["token"])
        self.service.answer(item["token"], 3)
        return self.service.collection.find_cards("rated:1")[0]

    def test_shared_note_has_four_native_cards_in_separate_decks(self):
        group = self.create()
        self.assertEqual((6, 24), (group["notes"], group["cards"]))
        self.assertEqual(4, len({lang["deck_id"] for lang in group["languages"]}))
        entry = group["entries"][0]
        self.assertEqual(4, len({t["card_id"] for t in entry["translations"]}))
        for translation in entry["translations"]:
            detail = self.service.card_detail(translation["card_id"])
            self.assertEqual(entry["id"], detail["note_id"])
            self.assertEqual(4, detail["sibling_count"])
            self.assertIn(translation["text"], detail["front_html"])
            if translation["reading"]:
                self.assertNotIn(translation["reading"], detail["front_html"])
                self.assertIn(translation["reading"], detail["back_html"])
            for other in entry["translations"]:
                if other["language"] != translation["language"]:
                    self.assertIn(other["text"], detail["back_html"])
        self.assertEqual(0, self.service.collection.db.scalar("select count(*) from revlog"))

    def test_comprehension_cards_show_only_word_meaning_and_optional_references(self):
        from bs4 import BeautifulSoup
        group = self.create()
        for entry in group["entries"]:
            for translation in entry["translations"]:
                detail = self.service.card_detail(translation["card_id"])
                self.assertEqual(translation["name"] + " comprehension", detail["card_type"])
                front = BeautifulSoup(detail["front_html"], "html.parser")
                self.assertEqual(translation["name"] + translation["text"], front.get_text(strip=True))
                self.assertNotIn(entry["meaning"], front.get_text())
                back = BeautifulSoup(detail["back_html"], "html.parser")
                self.assertIn(entry["meaning"], back.select_one(".meaning-check").get_text())
                references = back.select_one("details.references")
                self.assertIn("open", references.attrs)
                self.assertEqual("Other languages", references.summary.get_text())
                self.assertIsNone(back.select_one(".grading"))
                self.assertIsNone(front.select_one(".hint"))
                for instruction in ("Rate your", "before revealing", "Again:", "Do you understand"):
                    self.assertNotIn(instruction, back.get_text())

    def test_rating_only_updates_front_language_comprehension(self):
        group = self.create()
        spanish = group["languages"][0]
        question = self.service.next_card(spanish["deck_id"])
        self.assertEqual({"language": "es", "language_name": "Spanish", "skill": "written_comprehension"}, question["assessment"])
        revealed = self.service.reveal(question["token"])
        self.assertEqual(question["assessment"], revealed["assessment"])
        before = self.snapshot()
        self.service.answer(question["token"], 3)
        logs = self.service.collection.db.all("select cid,ease from revlog")
        self.assertEqual(1, len(logs))
        self.assertEqual(3, logs[0][1])
        changed = {cid for cid, state in self.snapshot().items() if state != before[cid]}
        self.assertEqual({logs[0][0]}, changed)
        sample = next(deck for deck in self.service.decks() if deck["name"] == "Local sample")
        self.assertNotIn("assessment", self.service.next_card(sample["id"]))

    def test_explicit_layout_upgrade_preserves_notes_schedules_logs_and_is_undoable(self):
        from anki_builder_app.interfaces.local_ui.multilingual import CONFIG_KEY
        group = self.create()
        reviewed = self.review_spanish(group)
        detail = self.service.card_detail(str(reviewed))
        self.service.save_note(str(reviewed), detail["token"],
                               {**detail["fields"], "Japanese": "manual correction"}, detail["tags"])
        col = self.service.collection
        model = col.get_note(int(group["entries"][0]["id"])).note_type()
        for template, language in zip(model["tmpls"], group["languages"], strict=True):
            template["name"] = language["name"] + " prompt"
            template["qfmt"] = "{{" + language["name"] + "}}"
            template["afmt"] = "{{Meaning}}"
        col.models.update_dict(model)
        registry = col.get_config(CONFIG_KEY)
        registry[0].pop("layout_version", None)
        col.set_config(CONFIG_KEY, registry, undoable=True)
        before = self.snapshot()
        notes = {nid: list(col.get_note(nid).items()) for nid in col.find_notes("")}
        logs = col.db.all("select * from revlog")
        self.assertTrue(self.service.language_sets()["sets"][0]["needs_comprehension_update"])
        self.service.upgrade_language_set(group["id"])
        self.assertFalse(self.service.language_sets()["sets"][0]["needs_comprehension_update"])
        self.assertEqual(before, self.snapshot())
        self.assertEqual(logs, col.db.all("select * from revlog"))
        self.assertEqual(notes, {nid: list(col.get_note(nid).items()) for nid in col.find_notes("")})
        self.assertEqual("Spanish comprehension", self.service.card_detail(str(reviewed))["card_type"])
        undo = self.service.undo_status()
        self.service.upgrade_language_set(group["id"])
        self.assertEqual(undo, self.service.undo_status())
        self.service.undo(undo["step"])
        self.assertTrue(self.service.language_sets()["sets"][0]["needs_comprehension_update"])
        self.assertEqual(before, self.snapshot())
        self.assertEqual("Spanish prompt", self.service.card_detail(str(reviewed))["card_type"])

    def test_simplifying_existing_comprehension_cards_preserves_ratings(self):
        from anki_builder_app.interfaces.local_ui.multilingual import CONFIG_KEY
        group = self.create()
        reviewed = self.review_spanish(group)
        col = self.service.collection
        model = col.get_card(reviewed).note_type()
        model["tmpls"][0]["afmt"] = "{{Meaning}}<p>Rate your understanding before revealing.</p>"
        col.models.update_dict(model)
        registry = col.get_config(CONFIG_KEY)
        registry[0]["layout_version"] = 2
        col.set_config(CONFIG_KEY, registry, undoable=True)
        before, logs = self.snapshot(), col.db.all("select * from revlog")
        self.service.upgrade_language_set(group["id"])
        self.assertEqual(before, self.snapshot())
        self.assertEqual(logs, col.db.all("select * from revlog"))
        self.assertNotIn("Rate your", self.service.card_detail(str(reviewed))["back_html"])
        self.assertEqual("Spanish comprehension", self.service.card_detail(str(reviewed))["card_type"])

    def test_direction_switch_and_shared_translation_edit_preserve_history(self):
        group = self.create()
        reviewed = self.review_spanish(group)
        detail = self.service.card_detail(str(reviewed))
        siblings = self.service.collection.get_note(int(detail["note_id"])).cards()
        self.assertEqual([0, 0, 0, 1], sorted(card.reps for card in siblings))
        before = self.snapshot()
        chinese = next(lang for lang in group["languages"] if lang["id"] == "zh")
        self.service.next_card(chinese["deck_id"])
        detail = self.service.card_detail(str(reviewed))
        fields = {**detail["fields"], "Japanese": "edited Japanese translation"}
        self.service.save_note(str(reviewed), detail["token"], fields, detail["tags"])
        self.assertEqual(before, self.snapshot())
        self.assertIn("edited Japanese translation", self.service.card_detail(str(reviewed))["back_html"])

    def test_expansion_preserves_edits_card_ids_schedules_and_logs(self):
        group = self.create()
        reviewed = self.review_spanish(group)
        detail = self.service.card_detail(str(reviewed))
        self.service.save_note(str(reviewed), detail["token"],
                               {**detail["fields"], "Spanish": "manual correction"}, detail["tags"])
        before, logs = self.snapshot(), self.service.collection.db.all("select * from revlog")
        self.service.add_set_language(group["id"], "fr")
        expanded = self.service.language_sets()["sets"][0]
        self.assertEqual((6, 30), (expanded["notes"], expanded["cards"]))
        self.assertEqual(before, {cid: state for cid, state in self.snapshot().items() if cid in before})
        self.assertEqual(logs, self.service.collection.db.all("select * from revlog"))
        self.assertEqual("manual correction", self.service.card_detail(str(reviewed))["fields"]["Spanish"])
        self.assertIn("French", self.service.card_detail(str(reviewed))["back_html"])
        french = next(lang for lang in expanded["languages"] if lang["id"] == "fr")
        self.assertEqual((6, 0), (french["cards"], french["reviews"]))
        all_cards = self.snapshot()
        self.service.add_set_language(group["id"], "fr")
        self.assertEqual(all_cards, self.snapshot())
        self.service.close()
        self.service.open()
        self.assertEqual(expanded, self.service.language_sets()["sets"][0])

    def test_sets_are_isolated_and_native_undo_restores_schema_and_cards(self):
        first = self.create()
        first_cards = self.snapshot()
        second = self.create("Travel", "travel")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(2, len(self.service.language_sets()["sets"]))
        self.service.undo(self.service.undo_status()["step"])
        self.assertEqual([first], self.service.language_sets()["sets"])
        self.assertEqual(first_cards, self.snapshot())
        self.service.add_set_language(first["id"], "fr")
        self.service.undo(self.service.undo_status()["step"])
        self.assertEqual([first], self.service.language_sets()["sets"])
        self.assertEqual(first_cards, self.snapshot())

    def test_expansion_is_scoped_to_one_set(self):
        first = self.create()
        second = self.create("Second", "travel", ["zh", "ja"])
        self.service.add_set_language(first["id"], "fr")
        groups = self.service.language_sets()["sets"]
        self.assertEqual(30, groups[0]["cards"])
        self.assertEqual(second, groups[1])

    def test_failed_expansion_rolls_back_new_deck_and_schema(self):
        group = self.create()
        col = self.service.collection
        note = col.get_note(int(group["entries"][0]["id"]))
        model = note.note_type()
        model["tmpls"][0]["name"] = "Manually renamed"
        col.models.update_dict(model)
        before_cards = self.snapshot()
        before_decks = self.service.decks()
        fields = [field["name"] for field in model["flds"]]
        with self.assertRaisesRegex(ValueError, "templates changed"):
            self.service.add_set_language(group["id"], "fr")
        self.assertEqual(before_cards, self.snapshot())
        self.assertEqual(before_decks, self.service.decks())
        self.assertEqual(fields, [field["name"] for field in col.models.get(model["id"])["flds"]])

    def test_invalid_requests_do_not_change_collection(self):
        self.create()
        before = self.snapshot()
        for args in [("Everyday", "everyday", ["es", "en"]), ("Bad::name", "everyday", ["es", "en"]),
                     ("Bad", "unknown", ["es", "en"]), ("Bad", "travel", ["es", "unknown"]),
                     ("Bad", "travel", ["es", "es"]), ("Bad", "travel", ["es"])]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.service.create_language_set(*args)
        with self.assertRaises(ValueError):
            self.service.add_set_language("missing", "fr")
        self.assertEqual(before, self.snapshot())
        self.assertEqual(1, len(self.service.language_sets()["sets"]))


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class MultilingualHttpTests(unittest.TestCase):
    def test_endpoints_require_write_token_and_reads_do_not_seed(self):
        from fastapi.testclient import TestClient
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        with TemporaryDirectory() as directory, TestClient(create_app(LocalCollection(Path(directory)))) as client:
            self.assertEqual([], client.get("/api/language-sets").json()["sets"])
            body = {"name": "Everyday", "sample": "everyday", "languages": ["es", "en", "zh", "ja"]}
            self.assertEqual(403, client.post("/api/language-sets", json=body).status_code)
            headers = {"X-Local-Token": client.get("/api/session").json()["token"]}
            response = client.post("/api/language-sets", json=body, headers=headers)
            self.assertEqual(200, response.status_code, response.text)
            update_path = f'/api/language-sets/{response.json()["id"]}/comprehension'
            self.assertEqual(403, client.post(update_path, json={}).status_code)
            self.assertEqual(200, client.post(update_path, json={}, headers=headers).status_code)
            path = f'/api/language-sets/{response.json()["id"]}/languages'
            self.assertEqual(403, client.post(path, json={"language": "fr"}).status_code)
            response = client.post(path, json={"language": "fr"}, headers=headers)
            self.assertEqual(200, response.status_code, response.text)
            self.assertEqual(30, client.get("/api/language-sets").json()["sets"][0]["cards"])
