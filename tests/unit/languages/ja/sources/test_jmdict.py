"""Tests for the JMdict Japanese source adapter."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock

from anki_builder_app.languages.ja.sources import jmdict
from anki_builder_app.languages.ja.sources.labels import SOURCE_JMDICT


class JapaneseJmdictTests(unittest.TestCase):
    def test_lookup_handles_blank_failure_and_limit(self) -> None:
        factory = Mock()
        source = jmdict.JapaneseJmDictSource(factory)
        self.assertEqual(source.lookup_entries(" "), [])
        factory.create.assert_not_called()

        failing = SimpleNamespace(lookup=Mock(side_effect=RuntimeError("db")))
        failing_factory = Mock()
        failing_factory.create.return_value = failing
        failing_source = jmdict.JapaneseJmDictSource(failing_factory)
        self.assertEqual(failing_source.lookup_entries("猫"), [])

        database = SimpleNamespace(lookup=Mock(return_value=SimpleNamespace(entries=[_raw_entry(), _raw_entry(2)])))
        database_factory = Mock()
        database_factory.create.return_value = database
        database_source = jmdict.JapaneseJmDictSource(database_factory)
        entries = database_source.lookup_entries("猫", limit=1)
        self.assertEqual(len(entries), 2)
        self.assertEqual({entry["_jmdict_id"] for entry in entries}, {"1"})
        self.assertEqual(database.lookup.call_args.args, ("猫",))
        self.assertEqual(database_source.lookup_entries("猫", limit=0), [])

    def test_source_reuses_one_client_per_thread_without_cross_thread_access(self) -> None:
        factory = _ThreadRecordingFactory()
        source = jmdict.JapaneseJmDictSource(factory)
        barrier = threading.Barrier(2)

        def lookup_twice(_index: int) -> None:
            barrier.wait(timeout=2)
            source.lookup_entries("猫")
            source.lookup_entries("猫")

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(lookup_twice, range(2)))

        self.assertEqual(len(factory.clients), 2)
        self.assertEqual({client.calls for client in factory.clients}, {2})
        self.assertEqual(len({client.owner_thread_id for client in factory.clients}), 2)

    def test_lookup_rejects_unrelated_results_for_japanese_form_queries(
        self,
    ) -> None:
        phrase = "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c"
        exact = _raw_entry(2)
        exact.kanji_forms = [SimpleNamespace(text=phrase, pri=[])]
        exact.kana_forms = [
            SimpleNamespace(
                text="\u3053\u306e\u304f\u3055\u3063\u305f\u305b\u304b\u3044"
            )
        ]
        unrelated = _raw_entry()
        unrelated.kanji_forms = [SimpleNamespace(text="\u4e5d", pri=[])]
        unrelated.kana_forms = [SimpleNamespace(text="\u304d\u3085\u3046")]
        database = SimpleNamespace(
            lookup=Mock(
                return_value=SimpleNamespace(entries=[unrelated, exact])
            )
        )
        factory = Mock()
        factory.create.return_value = database

        entries = jmdict.JapaneseJmDictSource(factory).lookup_entries(
            phrase,
            limit=1,
        )

        self.assertEqual(len(entries), 2)
        self.assertEqual(
            {entry["expression"] for entry in entries},
            {phrase},
        )
        self.assertEqual(
            {entry["_jmdict_id"] for entry in entries},
            {"2"},
        )

    def test_lookup_preserves_english_gloss_search_results(self) -> None:
        raw = _raw_entry()
        raw.kanji_forms = [SimpleNamespace(text="\u6c34\u5206", pri=[])]
        raw.kana_forms = [SimpleNamespace(text="\u3059\u3044\u3076\u3093")]
        database = SimpleNamespace(
            lookup=Mock(return_value=SimpleNamespace(entries=[raw]))
        )
        factory = Mock()
        factory.create.return_value = database

        entries = jmdict.JapaneseJmDictSource(factory).lookup_entries("water")

        self.assertEqual({entry["expression"] for entry in entries}, {"\u6c34\u5206"})

    def test_raw_entry_groups_senses_and_projects_forms_and_provenance(self) -> None:
        entries = jmdict._entries_from_raw(_raw_entry(), query="ねこ")

        self.assertEqual(len(entries), 2)
        noun = next(entry for entry in entries if entry["pos"] == "Noun")
        self.assertEqual(noun["expression"], "猫")
        self.assertEqual(noun["kana"], "ねこ")
        self.assertEqual(noun["definitions"], ["cat ; feline"])
        self.assertEqual(noun["alt_forms"], ["ネコ"])
        self.assertEqual(noun["_source"], SOURCE_JMDICT)
        self.assertEqual(noun["_jmdict_id"], "1")
        self.assertIn("%E7%8C%AB", noun["source_url"])
        self.assertEqual(
            noun["_sense_data"][0].usage_notes,
            (
                "Usage: usually written using kana alone",
                "Domain: zoology",
                "Dialect: Kansai-ben",
                "Note: familiar usage",
            ),
        )

    def test_raw_entry_rejects_missing_expression_or_definitions(self) -> None:
        self.assertEqual(jmdict._entries_from_raw(SimpleNamespace(), query=""), [])
        empty = _raw_entry()
        empty.senses = [SimpleNamespace(pos=["noun"], gloss=[])]
        self.assertEqual(jmdict._entries_from_raw(empty, query="猫"), [])

    def test_raw_entry_retains_definitions_when_no_valid_reading_exists(self) -> None:
        raw = _raw_entry()
        raw.kana_forms = []

        entries = jmdict._entries_from_raw(raw, query="\u732b")

        self.assertEqual(len(entries), 2)
        self.assertTrue(all(entry["kana"] == "" for entry in entries))
        self.assertTrue(
            all(entry["_pronunciation_options"] == () for entry in entries)
        )

    def test_raw_entry_preserves_reading_and_sense_restrictions(self) -> None:
        raw = SimpleNamespace(
            idseq=3,
            kanji_forms=[SimpleNamespace(text="\u4eca\u65e5", pri=["news1"])],
            kana_forms=[
                SimpleNamespace(
                    text="\u304d\u3087\u3046",
                    restr=["\u4eca\u65e5"],
                    info=[],
                    nokanji=False,
                ),
                SimpleNamespace(
                    text="\u3053\u3093\u306b\u3061",
                    restr=["\u4eca\u65e5"],
                    info=["out-dated or obsolete kana usage"],
                    nokanji=False,
                ),
            ],
            senses=[
                SimpleNamespace(
                    pos=["noun"],
                    gloss=[SimpleNamespace(text="today")],
                    stagk=["\u4eca\u65e5"],
                    stagr=["\u304d\u3087\u3046"],
                ),
                SimpleNamespace(
                    pos=[],
                    gloss=[SimpleNamespace(text="the present day")],
                    stagk=["\u4eca\u65e5"],
                    stagr=["\u3053\u3093\u306b\u3061"],
                ),
            ],
        )

        entries = jmdict._entries_from_raw(raw, query="\u4eca\u65e5")

        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(
            [option.value for option in entry["_pronunciation_options"]],
            ["\u304d\u3087\u3046", "\u3053\u3093\u306b\u3061"],
        )
        self.assertEqual(
            [
                (
                    sense.definition,
                    [option.value for option in sense.pronunciation_options],
                )
                for sense in entry["_sense_data"]
            ],
            [
                ("today", ["\u304d\u3087\u3046"]),
                ("the present day", ["\u3053\u3093\u306b\u3061"]),
            ],
        )
        obsolete = entry["_pronunciation_options"][1]
        self.assertEqual(
            [(item.category, item.label) for item in obsolete.provenance],
            [
                ("spelling", "Only with \u4eca\u65e5"),
                ("usage", "out-dated or obsolete kana usage"),
            ],
        )

    def test_display_expression_prefers_common_kanji_for_kana_queries(self) -> None:
        common = [SimpleNamespace(text="猫", pri=["news1"])]
        uncommon = [SimpleNamespace(text="猫", pri=[])]
        kana = [SimpleNamespace(text="ねこ")]

        self.assertEqual(jmdict._display_expression(common, kana, "ねこ"), "猫")
        self.assertEqual(jmdict._display_expression(uncommon, kana, "ねこ"), "ねこ")
        self.assertEqual(jmdict._display_expression(common, kana, "猫"), "猫")
        self.assertEqual(jmdict._display_reading(["ねこ"], "ねこ"), "ねこ")

    def test_display_expression_keeps_non_kanji_reading_as_kana(self) -> None:
        kanji = [SimpleNamespace(text="\u732b", pri=["news1"])]
        kana = [
            SimpleNamespace(
                text="\u30cd\u30b3",
                nokanji=True,
            )
        ]

        self.assertEqual(
            jmdict._display_expression(kanji, kana, "\u30cd\u30b3"),
            "\u30cd\u30b3",
        )

    def test_display_expression_honors_explicit_uncommon_kanji_restriction(
        self,
    ) -> None:
        kanji = [SimpleNamespace(text="\u732b", pri=[])]
        kana = [
            SimpleNamespace(
                text="\u306d\u3053",
                restr=["\u732b"],
                nokanji=False,
            )
        ]

        self.assertEqual(
            jmdict._display_expression(kanji, kana, "\u306d\u3053"),
            "\u732b",
        )

    def test_text_values_accepts_scalar_jmdict_restrictions(self) -> None:
        self.assertEqual(
            jmdict._text_values("\u4eca\u65e5"),
            ["\u4eca\u65e5"],
        )

    def test_display_pos_maps_supported_categories_and_fallback(self) -> None:
        cases = [
            (["noun", "suru verb"], "Noun / Suru Verb"),
            (["Godan verb"], "Verb"),
            (["adjective (keiyoushi)"], "I-adjective"),
            (["adjectival nouns"], "Na-adjective"),
            (["adverb"], "Adverb"),
            (["interjection"], "Interjection"),
            (["expression"], "Expression"),
            (["noun"], "Noun"),
            (["pronoun"], "Pronoun"),
            (["particle"], "Particle"),
            (["prefix"], "Prefix"),
            (["suffix"], "Suffix"),
            (["counter"], "Counter"),
            (["custom (label)"], "Custom"),
            ([], "Unspecified"),
        ]
        for values, expected in cases:
            with self.subTest(values=values):
                self.assertEqual(jmdict.display_pos(values), expected)


def _raw_entry(identifier: int = 1):
    return SimpleNamespace(
        idseq=identifier,
        kanji_forms=[SimpleNamespace(text="猫", pri=["news1"])],
        kana_forms=[SimpleNamespace(text="ねこ"), SimpleNamespace(text="ネコ")],
        senses=[
            SimpleNamespace(
                pos=["noun"],
                gloss=[SimpleNamespace(text="cat"), SimpleNamespace(text="feline")],
                misc=["usually written using kana alone"],
                field=["zoology"],
                dial=["Kansai-ben"],
                info=["familiar usage"],
            ),
            SimpleNamespace(
                pos=["expression"],
                gloss=[SimpleNamespace(text="cat expression")],
            ),
        ],
    )


class _ThreadRecordingFactory:
    def __init__(self) -> None:
        self.clients: list[_ThreadBoundClient] = []
        self._lock = threading.Lock()

    def create(self) -> "_ThreadBoundClient":
        client = _ThreadBoundClient(threading.get_ident())
        with self._lock:
            self.clients.append(client)
        return client


class _ThreadBoundClient:
    def __init__(self, owner_thread_id: int) -> None:
        self.owner_thread_id = owner_thread_id
        self.calls = 0

    def lookup(self, _term: str) -> SimpleNamespace:
        if threading.get_ident() != self.owner_thread_id:
            raise AssertionError("JMdict client crossed thread ownership")
        self.calls += 1
        return SimpleNamespace(entries=[])


if __name__ == "__main__":
    unittest.main()
