"""Starter lessons reuse native identities and keep language-local reviews separate."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class PathwayTests(unittest.TestCase):
    def setUp(self):
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.service = LocalCollection(Path(self.directory.name))
        self.service.open()
        self.addCleanup(self.service.close)

    def row(self, lesson_id):
        return next(row for row in self.service.pathway()["modules"] if row["id"] == lesson_id)

    def snapshot(self):
        return self.service.collection.db.all("select * from cards order by id")

    def test_chapters_lessons_coverage_and_read_only_projection(self):
        before = self.snapshot()
        path = self.service.pathway()
        self.assertEqual(10, len(path["chapters"]))
        self.assertEqual(list(range(30)), [module["depth"] for module in path["modules"]])
        self.assertEqual("greetings.courtesy", path["modules"][0]["id"])
        self.assertEqual("storytelling.reflection", path["modules"][-1]["id"])
        self.assertEqual("Starter draft", path["status"])
        self.assertEqual({"es": 95, "en": 108, "zh": 88, "ja": 67, "fr": 95}, {item["language"]: item["covered"] for item in path["coverage"]})
        for module in path["modules"]:
            self.assertEqual({"es", "en", "zh", "ja", "fr", "wuu"}, set(module["lessons"]))
            self.assertTrue(all(lesson["state"] == "new" for lesson in module["lessons"].values()))
        self.assertEqual(before, self.snapshot())
        self.assertEqual([], self.service.language_sets()["sets"])

    def test_prepare_is_idempotent_and_only_front_language_receives_review(self):
        result = self.service.prepare_lesson("greetings.courtesy", "es", cumulative=False)
        before = self.snapshot()
        self.assertEqual(result["id"], self.service.prepare_lesson("greetings.courtesy", "es", cumulative=False)["id"])
        self.assertEqual(before, self.snapshot())
        session = self.service.study_lesson("greetings.courtesy", "es", cumulative=False)
        card = self.service.next_card(session["deck_id"])
        self.assertEqual("es", card["assessment"]["language"])
        self.service.reveal(card["token"])
        self.service.answer(card["token"], 3)
        row = self.row("greetings.courtesy")
        self.assertEqual((1, 1, "practicing"), (row["lessons"]["es"]["practiced"], row["lessons"]["es"]["reviews"], row["lessons"]["es"]["state"]))
        for code in ("en", "zh", "ja", "fr"):
            self.assertEqual(0, row["lessons"][code]["practiced"])
        self.service.close()
        self.service.open()
        self.assertEqual(row, self.row("greetings.courtesy"))

    def test_adding_french_preserves_existing_card_rows(self):
        self.service.prepare_lesson("greetings.courtesy", "es", cumulative=False)
        before = self.snapshot()
        path = self.service.pathway()
        self.service.prepare_lesson("greetings.courtesy", "fr", cumulative=False)
        after = self.service.pathway()
        self.assertEqual([(m["id"], m["depth"]) for m in path["modules"]], [(m["id"], m["depth"]) for m in after["modules"]])
        self.assertEqual(4, self.row("greetings.courtesy")["lessons"]["fr"]["cards"])
        ids = {row[0] for row in before}
        self.assertEqual(before, [row for row in self.snapshot() if row[0] in ids])

    def test_legacy_words_reused_across_lessons_without_overwriting_edits(self):
        self.service.create_language_set("My everyday", "everyday", ["es", "en", "zh", "ja"])
        col = self.service.collection
        before = self.snapshot()
        old_notes = col.db.all("select * from notes order by id")
        self.service.prepare_lesson("everyday.food", "es", cumulative=False)
        ids = {row[0] for row in before}
        self.assertEqual(before, [row for row in self.snapshot() if row[0] in ids])
        note_ids = {row[0] for row in old_notes}
        self.assertEqual(old_notes, [row for row in col.db.all("select * from notes order by id") if row[0] in note_ids])
        self.assertEqual(6, self.row("everyday.food")["lessons"]["es"]["cards"])
        # Water and bread are reused; food preparation must not create new copies of them.
        for key in ("water.n", "bread.n"):
            self.assertEqual(1, sum(note["EntryID"] == key for note in [col.get_note(nid) for nid in col.find_notes("")] if "EntryID" in note))

    def test_language_specific_targets_have_separate_cards_and_labeled_related_patterns(self):
        self.service.prepare_lesson("introductions.identity", "ja", cumulative=False)
        row = self.row("introductions.identity")
        self.assertEqual((3, 4), (row["lessons"]["en"]["cards"], row["lessons"]["ja"]["cards"]))
        col = self.service.collection
        targets = [col.get_card(int(cid)) for cid in row["lessons"]["ja"]["card_ids"]]
        copula = [card for card in targets if card.note()["EntryID"].startswith("identity.copula::")]
        self.assertEqual({"は", "です"}, {card.note()["Japanese"] for card in copula})
        self.assertEqual(2, len({card.id for card in copula}))
        for card in copula:
            self.assertIn("Related patterns", card.answer())
            self.assertIn("私はアナです", card.answer().replace('<span class="target">', '').replace('</span>', ''))

    def test_existing_corrections_survive_language_expansion_and_lesson_switches(self):
        self.service.prepare_lesson("greetings.repair", "es", cumulative=False)
        col = self.service.collection
        row = self.row("greetings.repair")
        card = col.get_card(int(row["lessons"]["es"]["card_ids"][0]))
        note = card.note()
        note["Spanish"] = "manual correction"
        note["FrenchReferences"] = "manual reference correction"
        col.update_note(note)
        before = self.snapshot()
        self.service.prepare_lesson("greetings.repair", "fr", cumulative=False)
        ids = {item[0] for item in before}
        self.assertEqual(before, [item for item in self.snapshot() if item[0] in ids])
        updated = col.get_note(note.id)
        self.assertEqual("manual correction", updated["Spanish"])
        self.assertEqual("manual reference correction", updated["FrenchReferences"])
        session = self.service.study_lesson("greetings.repair", "es", cumulative=False)
        first = self.service.next_card(session["deck_id"])
        self.service.prepare_lesson("introductions.people", "es", cumulative=False)
        second = self.service.study_lesson("introductions.people", "es", cumulative=False)
        with self.assertRaises(ValueError):
            self.service.reveal(first["token"])
        scope = set(self.row("introductions.people")["lessons"]["es"]["card_ids"])
        self.assertTrue(all(str(cid) in scope for cid in col.find_cards("did:" + second["deck_id"])))
        self.assertEqual(0, col.db.scalar("select count(*) from revlog"))

    def test_all_lessons_prepare_without_errors_and_unknown_lessons_do_not_write(self):
        for module in self.service.pathway()["modules"]:
            with self.subTest(lesson=module["id"]):
                self.service.prepare_lesson(module["id"], "fr")
                self.service.prepare_lesson(module["id"], "wuu")
                for item in self.row(module["id"])["lessons"].values():
                    self.assertEqual(item["expected"], item["cards"])
        before = self.snapshot()
        for module, code in (("missing", "es"), ("greetings.courtesy", "missing")):
            with self.assertRaises(ValueError):
                self.service.prepare_lesson(module, code)
        self.assertEqual(before, self.snapshot())

    def test_word_readings_and_distinct_examples_cover_every_lesson(self):
        from anki_builder_app.interfaces.local_ui.recorded_course import shanghainese_lessons

        before = self.snapshot()
        modules = self.service.pathway()["modules"]
        source = shanghainese_lessons()
        self.assertEqual({lesson["id"] for lesson in modules}, set(source))
        self.assertEqual(91, len({row["clip"] for rows in source.values() for row in rows}))
        self.assertEqual(68, len({row["word_clip"] for rows in source.values() for row in rows}))
        for lesson in modules:
            for row in lesson["lessons"].values():
                self.assertEqual(0, row["cards"])
                self.assertGreaterEqual(len(row["terms"]), 3)
                self.assertTrue(all(term["reading"] and term["example_reading"] and term["example"] != term["form"]
                                    for term in row["terms"]))
            for term in lesson["lessons"]["wuu"]["terms"]:
                self.assertEqual({"es", "en", "zh", "ja", "fr"}, {ref["language"] for ref in term["references"]})
                self.assertTrue(all(ref["word"] and ref["example"] for ref in term["references"]))
        self.assertEqual(before, self.snapshot())

    def test_shanghainese_native_review_keeps_word_and_example_separate(self):
        lesson_id = "greetings.courtesy"
        self.service.prepare_lesson(lesson_id, "wuu", cumulative=False)
        cards = self.row(lesson_id)["lessons"]["wuu"]["card_ids"]
        session = self.service.study_lesson(lesson_id, "wuu", cumulative=False)
        first = self.service.next_card(session["deck_id"])
        self.assertEqual("wuu", first["assessment"]["language"])
        self.assertIn('class="word" lang="wuu"', first["front"])
        self.assertNotIn('class="context"', first["front"])
        revealed = self.service.reveal(first["token"])
        self.assertEqual(4, len(revealed["intervals"]))
        self.assertIn('class="context" lang="wuu"', revealed["back"])
        self.assertIn('class="reading example-reading"', revealed["back"])
        self.service.answer(first["token"], 2)
        self.service.prepare_lesson(lesson_id, "wuu", cumulative=False)
        self.assertEqual(cards, self.row(lesson_id)["lessons"]["wuu"]["card_ids"])
        self.assertEqual([2], self.service.collection.db.list("select ease from revlog"))

    def test_existing_shanghainese_schedule_and_edits_survive_translation_upgrade(self):
        from anki_builder_app.interfaces.local_ui import recorded_course

        lesson_id = "greetings.courtesy"
        self.service.prepare_lesson(lesson_id, "wuu", cumulative=False)
        session = self.service.study_lesson(lesson_id, "wuu", cumulative=False)
        first = self.service.next_card(session["deck_id"])
        self.service.reveal(first["token"])
        self.service.answer(first["token"], 4)

        col = self.service.collection
        model = col.models.get(col.get_config(recorded_course.CONFIG_KEY))
        cards = self.row(lesson_id)["lessons"]["wuu"]["card_ids"]
        note = col.get_card(int(cards[0])).note()
        note["Mandarin"] = "自订词条"
        col.update_note(note)
        model["tmpls"][0]["afmt"] = "{{FrontSide}}<p>{{English}}</p><p>{{Mandarin}}</p><p>{{Example}}</p>"
        col.models.update_dict(model)
        for name in recorded_course.EXTRA_FIELDS:
            col.models.remove_field(model, next(field for field in model["flds"] if field["name"] == name))
        col.models.update_dict(model)
        logs = col.db.all("select * from revlog")
        self.service.close()
        self.service.open()
        self.assertEqual(cards, self.row(lesson_id)["lessons"]["wuu"]["card_ids"])
        self.assertEqual(logs, self.service.collection.db.all("select * from revlog"))
        upgraded = self.service.card_detail(cards[0])
        self.assertIn("zy sio lin a, non ho!", upgraded["back_html"])
        self.assertIn("Bonjour", self.service.card_detail(cards[1])["back_html"])
        self.assertIn("自订词条", upgraded["back_html"])
        self.assertIn("¡Ah, Xiao Lin, hola!", upgraded["back_html"])

    def test_cumulative_default_includes_earlier_lessons_and_toggle_reuses_the_same_cards(self):
        from anki_builder_app.interfaces.local_ui import pathways
        self.service.prepare_lesson("greetings.repair", "es")
        first = self.row("greetings.courtesy")["lessons"]["es"]["card_ids"]
        current = self.row("greetings.repair")["lessons"]["es"]["card_ids"]
        self.assertEqual(4, len(first))
        self.assertEqual(6, len(current))
        cumulative = pathways.cards(self.service.collection, "greetings.repair", "es")
        lesson_only = pathways.cards(self.service.collection, "greetings.repair", "es", cumulative=False)
        self.assertEqual(set(first + current), set(cumulative))
        self.assertEqual(set(current), set(lesson_only))
        before = self.snapshot()
        logs = self.service.collection.db.all("select * from revlog")
        self.service.prepare_lesson("greetings.repair", "es", cumulative=False)
        self.assertEqual(before, self.snapshot())
        for enabled, expected in ((True, first + current), (False, current), (True, first + current)):
            session = self.service.study_lesson("greetings.repair", "es", cumulative=enabled)
            actual = self.service.collection.find_cards("did:" + session["deck_id"])
            self.assertEqual(set(expected), {str(cid) for cid in actual})
        self.assertEqual({row[0] for row in before}, {row[0] for row in self.snapshot()})
        self.assertEqual(logs, self.service.collection.db.all("select * from revlog"))

    def test_lesson_only_does_not_prepare_prior_material_and_cumulative_stops_at_selected_lesson(self):
        self.service.prepare_lesson("introductions.meeting", "fr", cumulative=False)
        self.assertEqual(0, self.row("greetings.courtesy")["lessons"]["fr"]["cards"])
        self.service.prepare_lesson("introductions.meeting", "fr")
        for lesson in ("greetings.courtesy", "greetings.repair", "introductions.meeting"):
            row = self.row(lesson)["lessons"]["fr"]
            self.assertEqual(row["expected"], row["cards"])
        self.assertEqual(0, self.row("introductions.people")["lessons"]["fr"]["cards"])
        self.assertEqual(0, self.service.collection.db.scalar("select count(*) from revlog"))

    def test_scope_change_does_not_force_future_reviews_or_reset_memory_state(self):
        self.service.prepare_lesson("greetings.repair", "es")
        session = self.service.study_lesson("greetings.courtesy", "es", cumulative=False)
        question = self.service.next_card(session["deck_id"])
        self.service.reveal(question["token"])
        self.service.answer(question["token"], 4)
        col = self.service.collection
        reviewed = col.find_cards("rated:1")[0]
        before = col.db.first("select due,ivl,reps,lapses,factor,data from cards where id = ?", reviewed)
        logs = col.db.all("select * from revlog")
        selected = self.service.study_lesson("greetings.repair", "es")
        self.assertNotIn(reviewed, col.find_cards("did:" + selected["deck_id"]))
        self.assertEqual(before, col.db.first("select due,ivl,reps,lapses,factor,data from cards where id = ?", reviewed))
        self.assertEqual(logs, col.db.all("select * from revlog"))

    def test_http_study_and_preparation_require_write_token(self):
        from fastapi.testclient import TestClient
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        with TemporaryDirectory() as d, TestClient(create_app(LocalCollection(Path(d)))) as client:
            self.assertEqual(30, len(client.get("/api/pathway").json()["modules"]))
            headers = {"X-Local-Token": client.get("/api/session").json()["token"]}
            for action in ("prepare", "study"):
                url = "/api/pathway/greetings.courtesy/" + action
                self.assertEqual(403, client.post(url, json={"language": "es"}).status_code)
                response = client.post(url, headers=headers, json={"language": "es"})
                self.assertEqual(200, response.status_code, response.text)
