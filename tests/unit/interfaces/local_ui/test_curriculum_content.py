"""Pure-data curriculum contracts; no Anki, network, or scheduler dependencies."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.interfaces.local_ui.curriculum_content import (
    LANGUAGES,
    audit_coverage,
    lesson_for_language,
    load_catalog,
    load_frequency_sources,
    normalize_wordform,
    validate_catalog,
)


class CurriculumContentTests(unittest.TestCase):
    def test_progression_is_paced_aligned_and_retains_legacy_addresses(self):
        catalog = load_catalog()
        self.assertEqual("generated-draft", catalog.status)
        self.assertEqual(10, len(catalog.chapters))
        self.assertEqual("greetings", catalog.chapters[0].chapter_id)
        self.assertEqual("storytelling", catalog.chapters[-1].chapter_id)
        self.assertEqual(list(range(10)), [c.order for c in catalog.chapters])
        self.assertEqual(list(range(8)), [m.depth for m in catalog.legacy_modules])
        for chapter in catalog.chapters:
            self.assertGreaterEqual(len(chapter.lessons), 2)
            for lesson in chapter.lessons:
                self.assertGreaterEqual(len(lesson.entries), 3)
                self.assertLessEqual(len(lesson.entries), 8)
                views = [
                    lesson_for_language(catalog, lesson.lesson_id, code)
                    for code in LANGUAGES
                ]
                self.assertEqual(
                    1, len({tuple(i.entry_id for i in v.items) for v in views})
                )
                for view in views:
                    self.assertLessEqual(sum(len(i.lexemes) for i in view.items), 12)
                    self.assertEqual(
                        (chapter.chapter_id, lesson.lesson_id),
                        (view.chapter_id, view.lesson_id),
                    )
        legacy = {
            (e.legacy.sample, e.legacy.entry_id)
            for c in catalog.chapters
            for lesson in c.lessons
            for e in lesson.entries
            if e.legacy
        }
        self.assertEqual(32, len(legacy))
        self.assertIn(("everyday", "water.n"), legacy)
        self.assertIn(("storytelling", "reflection"), legacy)

    def test_complete_records_have_readings_and_explicit_form_evidence(self):
        catalog = load_catalog()
        for chapter in catalog.chapters:
            for lesson in chapter.lessons:
                self.assertEqual(set(LANGUAGES), set(dict(lesson.language_notes)))
                for entry in lesson.entries:
                    self.assertEqual(
                        set(LANGUAGES), {r.language for r in entry.languages}
                    )
                    for record in entry.languages:
                        for lexeme in record.lexemes:
                            self.assertEqual(
                                lexeme.form, lexeme.text[lexeme.start : lexeme.end]
                            )
                            if record.language in ("zh", "ja"):
                                self.assertTrue(lexeme.reading)
                                self.assertTrue(lexeme.text_reading)
        identity = "introductions.identity"
        english = lesson_for_language(catalog, identity, "en")
        japanese = lesson_for_language(catalog, identity, "ja")
        self.assertEqual(1, len(english.items[0].lexemes))
        self.assertEqual(2, len(japanese.items[0].lexemes))
        self.assertEqual("am", english.items[0].lexemes[0].form)
        self.assertEqual(
            {"は", "です"}, {lexeme.form for lexeme in japanese.items[0].lexemes}
        )
        with self.assertRaisesRegex(ValueError, "language"):
            lesson_for_language(catalog, catalog.chapters[0].lessons[0].lesson_id, "de")

    def test_invalid_hierarchy_and_incomplete_records_are_rejected(self):
        catalog = load_catalog()
        chapter = catalog.chapters[0]
        lesson = chapter.lessons[0]
        entry = lesson.entries[0]
        variants = [
            replace(catalog, chapters=(chapter, *catalog.chapters)),
            replace(
                catalog,
                chapters=(
                    replace(chapter, lessons=(lesson, lesson)),
                    *catalog.chapters[1:],
                ),
            ),
            replace(
                catalog,
                chapters=(
                    replace(
                        chapter,
                        lessons=(
                            replace(
                                lesson,
                                entries=(
                                    replace(entry, languages=entry.languages[:-1]),
                                    *lesson.entries[1:],
                                ),
                            ),
                            *chapter.lessons[1:],
                        ),
                    ),
                    *catalog.chapters[1:],
                ),
            ),
        ]
        for invalid in variants:
            with (
                self.subTest(invalid=invalid.chapters[0].chapter_id),
                self.assertRaises(ValueError),
            ):
                validate_catalog(invalid)

    def test_snapshots_are_pinned_attributed_and_independent(self):
        sources = load_frequency_sources()
        self.assertEqual(set(LANGUAGES), {s.language for s in sources})
        self.assertEqual(5, len({s.url for s in sources}))
        for source in sources:
            self.assertEqual("CC-BY-SA-4.0", source.license)
            self.assertEqual(40, len(source.revision))
            self.assertEqual(500, len(source.items))
            self.assertEqual(list(range(1, 501)), [i.rank for i in source.items])
        first = {s.language: s.items[0].wordform for s in sources}
        self.assertEqual(
            {"es": "de", "en": "you", "zh": "的", "ja": "い", "fr": "de"}, first
        )

    def test_source_snapshot_tampering_is_rejected(self):
        data_dir = (
            Path(__file__).parents[4]
            / "anki_builder_app/interfaces/local_ui/curriculum_data"
        )
        with TemporaryDirectory() as directory:
            target = Path(directory)
            for file in data_dir.glob("*.json"):
                if file.name.startswith("frequency_") or file.name == "sources.json":
                    (target / file.name).write_bytes(file.read_bytes())
            path = target / "frequency_en.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["items"][0]["wordform"] = "fabricated"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum"):
                load_frequency_sources(target)

    def test_exact_membership_does_not_expand_substrings_synonyms_or_lemmas(self):
        catalog = load_catalog()
        sources = load_frequency_sources()
        reports = {r.language: r for r in audit_coverage(catalog, sources)}
        for source in sources:
            report = reports[source.language]
            self.assertEqual(500, report.total)
            self.assertEqual(500, report.covered + len(report.gaps))
            self.assertEqual(len(report.matches), report.covered)
            self.assertEqual(500, report.unique_source_forms)
        # "thank you" and "goodbye" do not earn "you" or "good" automatically.
        greetings = replace(catalog, chapters=(catalog.chapters[0],))
        limited = {r.language: r for r in audit_coverage(greetings, sources)}
        self.assertEqual(
            {"es": 5, "en": 6, "zh": 7, "ja": 3, "fr": 5},
            {code: report.covered for code, report in limited.items()},
        )
        self.assertNotIn("you", dict(limited["en"].matches))
        self.assertNotIn("good", dict(limited["en"].matches))
        # Representing a complete Japanese verb must not credit a tokenizer stem.
        self.assertNotIn("食べ", dict(reports["ja"].matches))
        self.assertNotIn("you", dict(reports["zh"].matches))
        self.assertEqual("é", normalize_wordform("E\u0301"))
        self.assertNotEqual(normalize_wordform("si"), normalize_wordform("sí"))

    def test_duplicate_targets_never_inflate_coverage_and_are_reported(self):
        catalog = load_catalog()
        sources = load_frequency_sources()
        original = audit_coverage(catalog, sources)
        repeated = audit_coverage(
            replace(catalog, chapters=(*catalog.chapters, catalog.chapters[0])), sources
        )
        self.assertEqual([r.covered for r in original], [r.covered for r in repeated])
        self.assertTrue(any(r.duplicates for r in repeated))

    def test_duplicate_source_forms_are_reported_without_extra_credit(self):
        catalog = load_catalog()
        source = next(s for s in load_frequency_sources() if s.language == "en")
        items = (
            source.items[0],
            replace(source.items[1], wordform="YOU"),
            *source.items[2:],
        )
        report = audit_coverage(catalog, (replace(source, items=items),))[0]
        self.assertEqual(500, report.total)
        self.assertEqual(499, report.unique_source_forms)
        self.assertEqual((("you", (1, 2)),), report.source_duplicates)
        self.assertEqual(report.unique_source_forms, report.covered + len(report.gaps))
        self.assertEqual(1, len(dict(report.matches)["you"]))

    def test_loader_rejects_fabricated_evidence_and_oversized_lessons(self):
        original = (
            Path(__file__).parents[4]
            / "anki_builder_app/interfaces/local_ui/curriculum_data/catalog.json"
        )
        for corruption in ("evidence", "reading", "pace"):
            with self.subTest(corruption=corruption), TemporaryDirectory() as directory:
                data = json.loads(original.read_text(encoding="utf-8"))
                lesson = data["chapters"][0]["lessons"][0]
                if corruption == "pace":
                    lesson["entries"] *= 3
                else:
                    lexeme = lesson["entries"][0]["languages"]["zh"][0]
                    lexeme["form" if corruption == "evidence" else "reading"] = (
                        "fabricated" if corruption == "evidence" else ""
                    )
                (Path(directory) / "catalog.json").write_text(
                    json.dumps(data), encoding="utf-8"
                )
                with self.assertRaises(ValueError):
                    load_catalog(Path(directory))


if __name__ == "__main__":
    unittest.main()
