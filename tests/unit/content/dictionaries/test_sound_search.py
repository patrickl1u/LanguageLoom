"""Combined homophone/near-sound results through real dictionary owners."""

from pathlib import Path
import tempfile
import unittest

from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.sound_search import (
    MandarinSoundIndex,
    MandarinSoundSearch,
    SoundWord,
)
from anki_builder_app.languages.chinese.phonetics import parse_pinyin
from tests.fixtures.mandarin_sounds import DictionaryHttp, Frequencies, entry


class SoundSearchTests(unittest.TestCase):
    def test_literal_meanings_are_not_usage_labels(self):
        for gloss in (
            "old",
            "rare",
            "radical",
            "surname",
            "given name",
            "old person",
            "political radical",
        ):
            with self.subTest(gloss=gloss):
                self.assertFalse(SoundWord("字", "字", "zì", (gloss,)).restricted)
        for gloss in (
            "(old) fixture",
            "(rare) fixture",
            "surname Zhang",
            "old variant of 字[zi4]",
        ):
            with self.subTest(gloss=gloss):
                self.assertTrue(SoundWord("字", "字", "zì", (gloss,)).restricted)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "cedict.u8"
        self.path.write_text(
            "揍 揍 [zou4] /hit/\n奏 奏 [zou4] /play/\n"
            "粥 粥 [zhou1] /congee/\n周 周 [zhou1] /week/\n洲 洲 [zhou1] /continent/\n"
            "舟 舟 [zhou1] /boat/\n州 州 [zhou1] /state/\n週 周 [zhou1] /week/\n"
            "肘 肘 [zhou3] /elbow/\n走 走 [zou3] /walk/\n"
            "便宜 便宜 [pian2 yi5] /cheap/\n便宜 便宜 [pian2 yi2] /convenient/\n"
            "偏移 偏移 [pian1 yi2] /shift/\n羽 羽 [yu3] /feather/\n"
            "雨 雨 [yu3] /rain/\n玉 玉 [yu4] /jade/\n",
            encoding="utf-8",
        )
        self.http = DictionaryHttp()
        self.frequencies = Frequencies({"周": 100, "粥": 20})
        self.service = MandarinSoundSearch(
            MandarinSoundIndex(CedictSource(self.path)),
            self.frequencies,
            self.http.source(),
        )

    def search(self, term, pinyin, entries=()):
        query = self.service.resolve_query(
            term, entries=entries or (entry(term, pinyin),), preferred=pinyin
        )
        return self.service.search(term, query=query, entries=entries)

    def test_both_kinds_and_sources_share_one_deduplicated_shortlist(self):
        rows = (entry("謅", "zhōu", homophones=("舟", "侜", "週", "周")),)
        self.http.rows["侜"] = [entry("侜", "zhōu", "to deceive")]
        result = self.search("謅", "zhōu", rows)
        self.assertEqual(len(result.suggestions), 5)
        self.assertEqual(sum(c.exact for c in result.suggestions), 3)
        candidates = {c.word.traditional: c for c in result.candidates}
        self.assertEqual(candidates["舟"].sources, ("CC-CEDICT", "Kaikki homophone"))
        self.assertEqual(candidates["侜"].sources, ("Kaikki homophone",))
        self.assertEqual(candidates["侜"].word.definitions, ("to deceive",))
        self.assertEqual(
            len({(c.word.simplified, c.reading) for c in result.candidates}),
            len(result.candidates),
        )
        self.assertEqual(self.http.calls, ["侜"])

    def test_missing_links_keep_local_matches_and_transfer_empty_slots(self):
        result = self.search("揍", "zòu")
        self.assertEqual(sum(c.exact for c in result.suggestions), 1)
        self.assertEqual(len(result.suggestions), 5)
        self.assertNotIn("揍", [c.word.traditional for c in result.candidates])
        congee = next(c for c in result.candidates if c.word.traditional == "粥")
        self.assertEqual(congee.distance, 2)
        self.assertEqual(congee.word.pinyin, "zhōu")
        self.assertFalse(self.http.calls)

    def test_bad_links_other_dialects_and_frequency_cannot_admit_zhou_for_yu(self):
        self.frequencies.counts["周"] = 10**20
        self.http.rows["周"] = [entry("周", "zhōu", "week")]
        self.http.rows["粤"] = [entry("粤", "yǔ", "not a Mandarin relation")]
        for pinyin in ("yǔ", "yù"):
            rows = (
                entry("與", pinyin, homophones=("周", "粥")),
                entry(
                    "與",
                    pinyin,
                    homophones=("粤",),
                    tags=["Cantonese", "Standard-Chinese"],
                ),
            )
            result = self.search("與", pinyin, rows)
            self.assertTrue(result.candidates)
            self.assertTrue(
                all(
                    c.word.traditional not in {"周", "週", "粥", "粤"}
                    for c in result.candidates
                )
            )
        self.assertNotIn("粤", self.http.calls)

    def test_linked_target_uses_only_its_matching_reading_definition(self):
        self.http.rows["粥"] = [
            entry("粥", "yù", "archaic sell"),
            entry("粥", "zhōu", "congee"),
        ]
        result = self.search("與", "yù", (entry("與", "yù", homophones=("粥",)),))
        candidate = next(c for c in result.candidates if c.word.traditional == "粥")
        self.assertEqual(candidate.word.pinyin, "yù")
        self.assertEqual(candidate.word.definitions, ("archaic sell",))
        self.assertTrue(candidate.exact)

    def test_known_reading_is_not_broadened_and_inference_has_no_sandhi(self):
        fallback = self.service.resolve_query(
            "便宜", entries=(entry("便宜", "invalid!"),), preferred="piányi"
        )
        self.assertEqual(fallback.source, "CC-CEDICT")
        self.assertEqual(fallback.reading, parse_pinyin("pian2 yi5"))
        query = self.service.resolve_query("便宜", entries=(), preferred="piányi")
        result = self.service.search("便宜", query=query)
        self.assertNotIn("偏移", [c.word.traditional for c in result.candidates])
        other = self.service.resolve_query("便宜", entries=(), preferred="piányí")
        self.assertEqual(
            next(
                c
                for c in self.service.search("便宜", query=other).candidates
                if c.word.traditional == "偏移"
            ).distance,
            1,
        )
        inferred = self.service.resolve_query("你好", entries=(), preferred="ní hǎo")
        self.assertEqual(inferred.reading, parse_pinyin("ni3 hao3"))
        self.assertEqual(inferred.source, "Inferred citation reading")
        self.assertIsNone(self.service.resolve_query("abc", entries=()))

    def test_bounded_direct_lookups_failed_targets_and_no_recursion(self):
        targets = tuple("甲乙丙丁戊己庚辛")
        rows = (entry("謅", "zhōu", homophones=targets),)
        self.http.rows["甲"] = [entry("甲", "zhōu", "fixture", homophones=("癸",))]
        result = self.search("謅", "zhōu", rows)
        self.assertEqual(self.http.calls, list(targets[:5]))
        self.assertTrue(any(c.word.traditional == "甲" for c in result.candidates))
        self.assertTrue(any(c.word.traditional == "粥" for c in result.candidates))

    def test_sound_order_survives_frequency_failure_and_index_is_cached(self):
        result = self.search("揍", "zòu")
        for candidate in result.candidates:
            self.assertLessEqual(candidate.rank_cost, candidate.distance)
            self.assertGreaterEqual(candidate.rank_cost, candidate.distance - 2.0)
        self.path.unlink()
        self.frequencies.unavailable = True
        offline = self.search("揍", "zòu")
        self.assertTrue(offline.frequency_unavailable)
        self.assertEqual(len(offline.candidates), len(result.candidates))
        self.assertTrue(all(c.rank_cost == c.distance for c in offline.candidates))
        self.assertEqual(offline, self.search("揍", "zòu"))

    def test_unavailable_local_asset_does_not_disable_kaikki_or_invent_results(self):
        self.path.unlink()
        self.http.rows["侜"] = [entry("侜", "zhōu", "deceive")]
        result = self.search("謅", "zhōu", (entry("謅", "zhōu", homophones=("侜",)),))
        self.assertEqual([c.word.traditional for c in result.suggestions], ["侜"])
        self.assertFalse(self.service.search("abc", query=None).candidates)
        self.assertTrue(self.service.search("abc", query=None).message)

    def test_verified_variants_use_canonical_spelling_and_frequency_without_duplicates(
        self,
    ):
        self.path.write_text(
            "草 草 [cao3] /grass/\n艸 草 [cao3] /variant of 草[cao3]/\n"
            "艹 艹 [cao3] /grass radical 草字頭兒/\n懆 懆 [cao3] /anxious/\n"
            "胞子 胞子 [bao1 zi3] /variant of 孢子[bao1 zi3]/\n"
            "孢子 孢子 [bao1 zi3] /spore/\n包子 包子 [bao1 zi5] /steamed bun/\n",
            encoding="utf-8",
        )
        self.frequencies.counts = {"艸": 100, "草": 100}
        result = self.search("操", "cǎo")
        words = [c.word.traditional for c in result.suggestions]
        self.assertEqual(words[0], "草")
        self.assertNotIn("艸", words)
        grass = result.suggestions[0]
        self.assertEqual(grass.word.definitions, ("grass",))
        self.assertIn("艸", grass.word.aliases)
        self.assertEqual(grass.rank_cost, -2)
        spores = self.search("包紙", "bāo zhǐ")
        self.assertEqual(
            [
                c.word.traditional
                for c in spores.candidates
                if c.reading == parse_pinyin("bao1 zi3")
            ],
            ["孢子"],
        )
        self.assertNotIn("variant", spores.candidates[0].word.definitions[0])
        # Input aliases must not suggest their own canonical word back.
        self.assertNotIn(
            "草", [c.word.traditional for c in self.search("艸", "cǎo").candidates]
        )
        linked = self.search("艸", "cǎo", (entry("艸", "cǎo", homophones=("草",)),))
        self.assertNotIn("草", [c.word.traditional for c in linked.candidates])
        self.assertNotIn("草", self.http.calls)

    def test_cycles_ambiguous_links_and_different_readings_are_not_merged(self):
        self.path.write_text(
            "甲 甲 [jia3] /variant of 乙[jia3]/\n乙 乙 [jia3] /variant of 甲[jia3]/\n"
            "丙 丙 [jia3] /variant of 丁[jia3]/variant of 戊[jia3]/\n"
            "丁 丁 [jia3] /first fixture/\n戊 戊 [jia3] /second fixture/\n"
            "己 己 [jia3] /variant of 庚[jia4]/\n庚 庚 [jia4] /other reading/\n"
            "辛 辛 [jia3] /variant of 壬[jia3]/\n",
            encoding="utf-8",
        )
        result = self.search("假", "jiǎ")
        self.assertEqual(
            {c.word.traditional for c in result.candidates}, set("甲乙丙丁戊己庚辛")
        )

    def test_everyday_reading_wins_without_erasing_specialized_reading_or_definitions(
        self,
    ):
        self.path.write_text(
            "綠 绿 [lu4] /used in names/\n綠 绿 [lu:4] /green/\n"
            "鹿 鹿 [lu4] /deer/\n露 露 [lu4] /dew/\n",
            encoding="utf-8",
        )
        result = self.search("路", "lù")
        self.assertEqual(sum(c.word.traditional == "綠" for c in result.candidates), 2)
        green = next(c for c in result.suggestions if c.word.traditional == "綠")
        self.assertEqual(green.reading, parse_pinyin("lv4"))
        self.assertEqual(green.word.definitions, ("green",))
        self.assertFalse(green.exact)
        self.assertTrue(result.suggestions[0].exact)

    def test_frequency_can_promote_two_change_match_but_never_over_exact(self):
        self.frequencies.counts = {"粥": 10_000, "走": 1}
        result = self.search("揍", "zòu")
        words = [c.word.traditional for c in result.suggestions]
        self.assertEqual(words[:2], ["奏", "粥"])
        self.assertLess(words.index("粥"), words.index("走"))

    def test_local_phase_does_not_contact_any_external_port(self):
        query = self.service.resolve_query("揍", entries=(entry("揍", "zòu"),))
        local = self.service.local("揍", query=query)
        self.assertTrue(local.suggestions)
        self.assertFalse(self.frequencies.calls)
        self.assertFalse(self.http.calls)

    def test_kaikki_usage_tags_do_not_demote_mixed_ordinary_definitions(self):
        tagged = entry("侜", "zhōu", "deceive")
        tagged["senses"][0]["tags"] = ["archaic"]
        mixed = entry("啁", "zhōu", "birdsong", "old fixture")
        mixed["senses"][1]["tags"] = ["archaic"]
        self.http.rows.update({"侜": [tagged], "啁": [mixed]})
        result = self.search(
            "謅", "zhōu", (entry("謅", "zhōu", homophones=("侜", "啁")),)
        )
        words = {c.word.traditional: c.word for c in result.candidates}
        self.assertTrue(words["侜"].restricted)
        self.assertEqual(words["侜"].definitions, ("(archaic) deceive",))
        self.assertFalse(words["啁"].restricted)

    def test_alias_chains_require_attested_targets_and_keep_non_alias_meanings(self):
        self.path.write_text(
            "甲 甲 [jia3] /variant of 乙[jia3]/\n乙 乙 [jia3] /variant of 丙[jia3]/\n"
            "丙 丙 [jia3] /fixture word/\n丁 丁 [jia3] /variant of 丙[jia3]/separate meaning/\n",
            encoding="utf-8",
        )
        result = self.search("假", "jiǎ")
        self.assertEqual({c.word.traditional for c in result.candidates}, {"丙", "丁"})
        canonical = next(
            c.word for c in result.candidates if c.word.traditional == "丙"
        )
        self.assertEqual(set(canonical.aliases), set("甲乙丙"))
        self.assertEqual(canonical.definitions, ("fixture word",))

    def test_partial_frequency_failure_discards_partial_counts(self):
        # The port reports unavailability even if a provider returned some data.
        self.frequencies.counts = {"粥": 10_000}
        self.frequencies.unavailable = True
        result = self.search("揍", "zòu")
        self.assertTrue(result.frequency_unavailable)
        self.assertTrue(all(c.rank_cost == c.distance for c in result.candidates))

    def test_three_and_four_syllable_inputs_match_whole_words_without_expanding_budget(
        self,
    ):
        self.path.write_text(
            "計算機 计算机 [ji4 suan4 ji1] /computer/\n"
            "公共汽車 公共汽车 [gong1 gong4 qi4 che1] /bus/\n",
            encoding="utf-8",
        )
        for term, expected in (("記算機", "計算機"), ("公共氣車", "公共汽車")):
            with self.subTest(term=term):
                query = self.service.resolve_query(term, entries=())
                result = self.service.search(term, query=query)
                self.assertEqual(result.suggestions[0].word.traditional, expected)
                self.assertTrue(result.suggestions[0].exact)
        self.assertTrue(self.search("記酸機", "ji4 suan1 ji1").suggestions)
        self.assertFalse(self.search("氣蒜七", "qi4 suan4 qi1").suggestions)
        self.assertFalse(self.search("算機", "suan4 ji1").suggestions)
        self.assertIsNone(self.service.resolve_query("人工智慧學", entries=()))
