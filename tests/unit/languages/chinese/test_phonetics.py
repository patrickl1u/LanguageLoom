"""Citation syllables and explicit confusion families, not TTS guesses."""

import unittest

from anki_builder_app.languages.chinese.phonetics import parse_pinyin, sound_distance


class PhoneticsTests(unittest.TestCase):
    def test_normalization(self):
        for values in (
            ("lǜ", "lv4", "lu:4", "lü4"),
            ("liú", "liu2", "liou2"),
            ("guī", "gui1", "guei1"),
            ("lún", "lun2", "luen2"),
            ("jū", "ju1", "jü1"),
            ("nǐhǎo", "ni3hao3", "ni3 hao3", "nǐ-hǎo"),
        ):
            with self.subTest(values=values):
                self.assertEqual(len({parse_pinyin(v) for v in values}), 1)
        self.assertNotEqual(parse_pinyin("lu4"), parse_pinyin("lv4"))
        self.assertNotEqual(parse_pinyin("xian1"), parse_pinyin("xi1'an1"))
        self.assertEqual(parse_pinyin("ma0"), parse_pinyin("ma5"))
        self.assertIsNone(parse_pinyin("ma")[0].tone)
        self.assertEqual(parse_pinyin("ma", omitted_tone=5)[0].tone, 5)

    def test_each_chart_family_and_combined_tone(self):
        for heard, candidate in (
            ("zou4", "zhou1"),
            ("cao3", "chao3"),
            ("san1", "shan1"),
            ("ba1", "pa1"),
            ("du4", "tu4"),
            ("ge1", "ke1"),
            ("ji1", "qi1"),
            ("zhao1", "chao1"),
            ("zao1", "cao1"),
            ("nao3", "lao3"),
            ("jin1", "jing1"),
            ("ban1", "bang1"),
            ("ben1", "beng1"),
            ("guan1", "guang1"),
            ("lu4", "lv4"),
            ("mai3", "mai2"),
            ("zi1", "zhi1"),
            ("ma1", "ma5"),
        ):
            with self.subTest(heard=heard, candidate=candidate):
                self.assertIsNotNone(
                    sound_distance(parse_pinyin(heard), parse_pinyin(candidate))
                )
        distance, differences = sound_distance(
            parse_pinyin("zou4"), parse_pinyin("zhou1")
        )
        self.assertEqual(distance, 2)
        self.assertEqual([d.component for d in differences], ["initial", "tone"])

    def test_features_generalize_beyond_the_old_pair_list(self):
        for heard, candidate, cost in (
            ("ma1", "na1", 1),  # nasal place
            ("lan2", "ran2", 1),  # liquids
            ("ba1", "da1", 1),  # stop place
            ("dao1", "gao1", 1),
            ("pao1", "tao1", 1),
            ("tao1", "kao1", 1),
            ("ba1", "fa1", 1),  # one documented labial contrast
            ("ji1", "xi1", 1),  # affricate/fricative
            ("qi1", "xi1", 1),
            ("zao1", "sao1", 1),
            ("cao1", "sao1", 1),
            ("zhao1", "shao1", 1),
            ("chao1", "shao1", 1),
            ("na1", "la1", 1),  # one nasal/lateral contrast
            ("ba1", "pa1", 1),  # aspiration, not voicing
            ("li1", "lv1", 1),  # rounding
            ("lu1", "lv1", 1),  # backness, without a listener-L1 weighting
            ("lian1", "liang1", 1),  # nasal place, no allophone charge
            ("liang1", "lang1", 1),  # lost glide
            ("zi1", "zhi1", 1),  # conditioned apical vowel
        ):
            with self.subTest(heard=heard, candidate=candidate):
                a, b = parse_pinyin(heard), parse_pinyin(candidate)
                self.assertEqual(sound_distance(a, b)[0], cost)
                self.assertEqual(sound_distance(b, a)[0], cost)

    def test_strong_matches_reject_unrelated_or_chained_changes(self):
        for heard, candidate in (
            ("yu3", "zhou1"),
            ("yu4", "zhou1"),
            ("yu3", "xu3"),
            ("ba1", "ga1"),
            ("ba1", "pang1"),
            ("na1 na1", "la1 la1"),
            ("zi1 zi1", "zhi1 zhi1"),
            ("ma1 ma1", "ma2 ma2"),
            ("li1", "lu1"),
            ("lan1", "lang2 ma1"),
            ("ma", "ma1"),
            ("ma", "ma"),
        ):
            with self.subTest(heard=heard, candidate=candidate):
                self.assertIsNone(
                    sound_distance(parse_pinyin(heard), parse_pinyin(candidate))
                )

    def test_two_supported_contrasts_are_not_chained(self):
        pairs = (
            ("zhou1", "zou1"),
            ("chao1", "cao1"),
            ("shan1", "san1"),
            ("ba1", "pa1"),
            ("da1", "ta1"),
            ("ge1", "ke1"),
            ("ji1", "qi1"),
            ("zhao1", "chao1"),
            ("zao1", "cao1"),
            ("na1", "la1"),
            ("ban1", "bang1"),
            ("ben1", "beng1"),
            ("bin1", "bing1"),
            ("lian1", "liang1"),
            ("guan1", "guang1"),
            ("wen1", "weng1"),
            ("lu1", "lv1"),
            ("zhi1", "zi1"),
        )
        for left, right in pairs:
            for second_left, second_right in pairs:
                with self.subTest(left=left, second_left=second_left):
                    self.assertIsNone(
                        sound_distance(
                            parse_pinyin(f"{left} {second_left}"),
                            parse_pinyin(f"{right} {second_right}"),
                        )
                    )

    def test_scope_and_invalid_inputs(self):
        self.assertIsNone(sound_distance((), ()))
        self.assertIsNone(sound_distance(parse_pinyin("ma1") * 5, parse_pinyin("ma1") * 5))
        self.assertIsNone(sound_distance(parse_pinyin("ma1"), parse_pinyin("ma1 ma1")))
        self.assertIsNone(sound_distance(parse_pinyin("ma1"), parse_pinyin("qi1")))
        for value in (
            "",
            "hello!",
            "粥",
            "ni9",
            "nǐ3",
            "ni3 ni3 ni3 ni3 ni3",
            "a" * 1000,
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_pinyin(value)
