"""Dictionary evidence never turns an ambiguous spelling into a sense verdict."""

import unittest
from dataclasses import dataclass

from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy, beginner_choices
from anki_builder_app.languages import DictionaryBundle
from tests.helpers.beginner_forms import FormDictionaryFixture


@dataclass(frozen=True)
class Candidate:
    text: str
    translation: str = ""
    source_filter: str = "general"


def bundle(word, definition, forms=()):
    return DictionaryBundle("character", "Character", (definition,), "", "", "",
                            entries=({"word": word, "senses": [{"glosses": [definition]}],
                                      "forms": [{"form": f, "tags": ["alternative"]} for f in forms]},))


class BeginnerFormTests(unittest.TestCase):
    def setUp(self):
        self.policy = BeginnerFormPolicy(FormDictionaryFixture({
            simp: [{"simp": simp, "trad": trad, "glosses": [gloss]} for trad, gloss in rows]
            for simp, rows in {
                "丑": [("丑", "earthly branch"), ("醜", "ugly")],
                "发": [("發", "send"), ("髮", "hair")],
                "干": [("干", "shield"), ("乾", "dry"), ("幹", "do")],
                "台": [("台", "variant of 臺[tai2]"), ("臺", "platform")],
            }.items()
        }))

    def test_collision_families_exclude_only_conflicting_original_spelling(self):
        for target, definition, simplified, conflict, compatible in (
            ("丑", "earthly branch", "丑", "我很醜。", None),
            ("醜", "ugly", "丑", None, "我很醜。"),
            ("髮", "hair", "发", "他發出聲音。", "她的頭髮很長。"),
            ("乾", "dry", "干", "他幹得很好。", "衣服已經乾了。"),
        ):
            with self.subTest(target=target):
                context = self.policy.context(bundle(target, definition), (definition,), self.policy.families((simplified,)))
                if conflict:
                    self.assertEqual(context.evidence(conflict), 2)
                if compatible:
                    self.assertEqual(context.evidence(compatible), 0)
                self.assertEqual(context.evidence(f"这是{simplified}。"), 1)

    def test_reported_sentences_are_removed_but_simplified_and_mixed_remain_unknown(self):
        context = self.policy.context(bundle("丑", "earthly branch"), ("earthly branch",), self.policy.families(("丑",)))
        rows = [Candidate(t) for t in ("我很醜。", "真是個醜聞！", "這把椅子很醜。", "我很丑。", "丑和醜不同。")]
        result = beginner_choices(rows, context, limit=12, tatoeba_limit=3)
        self.assertEqual(result, rows[3:])

    def test_declared_alternatives_redirects_and_unknown_definitions_are_not_rejected(self):
        context = self.policy.context(bundle("臺", "platform"), ("platform",), self.policy.families(("台",)))
        self.assertNotEqual(context.evidence("他走上台。"), 2)
        alternative = self.policy.context(bundle("發", "send", ("髮",)), ("send",), self.policy.families(("发",)))
        self.assertEqual(alternative.evidence("這個髮很好。"), 0)
        for missing_bundle, definitions in ((None, ("hair",)), (bundle("發", "send"), ("custom",)),
                                            (bundle("發", "send"), ("send", "custom"))):
            unknown = self.policy.context(missing_bundle, definitions, self.policy.families(("发",)))
            self.assertEqual(unknown.evidence("她的頭髮很長。"), 1)

    def test_filtering_precedes_dedupe_and_source_cap_without_mutating_records(self):
        context = self.policy.context(bundle("醜", "ugly"), ("ugly",), self.policy.families(("丑",)))
        uncertain = Candidate("我很丑。", "translated unknown", "tatoeba")
        supported = Candidate("我很醜。", "", "general")
        rows = [uncertain, supported, Candidate("這把椅子很醜。", "chair", "tatoeba")]
        chosen = beginner_choices(rows, context, limit=12, tatoeba_limit=3)
        self.assertIs(chosen[0], supported)
        self.assertEqual(rows[0], uncertain)
        self.assertEqual(len(chosen), 2)

    def test_unambiguous_scripts_and_same_spelling_meanings_keep_existing_order(self):
        for word in ("學習", "苹果", "净土", "刷牙", "搬家"):
            context = self.policy.context(bundle(word, "meaning"), ("meaning",), self.policy.families((word,)))
            rows = [Candidate(f"我喜歡{word}。"), Candidate(f"他也喜歡{word}。")]
            self.assertEqual(beginner_choices(rows, context, limit=12, tatoeba_limit=3), rows)
