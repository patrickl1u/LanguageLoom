"""Association evidence cannot be created by duplication or missing judgments."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.beginner_context_association_trial import (
    DIMENSIONS, POLICY, Document, association, bonus_for, context_words, evaluate,
    import_review, propose, sample_documents, sha, verify_protocol, visible, write_once,
)
from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker, INITIAL_BEGINNER_POLICY
from anki_builder_app.languages.chinese.script import to_simplified
from tests.unit.content.examples.test_readability import _Frequencies


def record(text, source="general", english="Original translation"):
    return {"text": text, "translation": english, "source_filter": source}


def case(rows, term="电梯", sense="elevator"):
    return {"batch": {"term": term, "sense": sense, "pos": "Noun", "siblings": []},
            "records": rows, "split": "heldout", "variants": {"corrected": {"full_rank": list(rows)}}}


def label(context="useful"):
    return {**dict.fromkeys(DIMENSIONS, "yes"), "teaching_context": context, "rationale": "Fixture judgment"}


class BeginnerContextAssociationTrialTests(unittest.TestCase):
    def test_no_supported_clue_preserves_real_ranker_order_and_original_records(self):
        rows = {rid: {**record(text), "source_label": "fixture", "example_source": "fixture", "example_flag": "", "ref": "fixture:1"} for rid, text in (("a", "我坐电梯。"), ("b", "他坐电梯。"))}
        cases = {"one": case(rows)}
        cases["one"]["variants"]["corrected"]["visible"] = ["a", "b"]
        before = deepcopy(cases)
        ranker = ChineseBeginnerExampleRanker(_Frequencies(unavailable=True), to_simplified, INITIAL_BEGINNER_POLICY)
        result = propose(cases, ranker)["cases"]["one"]
        self.assertEqual(result["baseline"], result["proposed"])
        self.assertEqual(cases, before)
        self.assertEqual(result["scored"]["a"]["original"], rows["a"])
        self.assertEqual(result["scored"]["a"]["bonus"], 0)

    def test_support_excludes_candidate_and_needs_three_other_sentences_and_two_sources(self):
        query = Document("lift", "query", "a", ("楼",))
        support = [Document("lift", str(i), source, ("楼",)) for i, source in enumerate(("a", "a", "b"))]
        other = Document("shop", "other", "a", ("卖",))
        self.assertEqual(association(query, (query, *support[:2], other)), [])
        self.assertEqual(association(query, tuple(Document(d.group, d.key, "a", d.words) for d in support) + (other,)), [])
        clues = association(query, (*support, other))
        self.assertEqual(clues[0]["support_sentences"], 3)
        self.assertEqual(clues[0]["sources"], ["a", "b"])
        self.assertNotIn(query.key, clues[0]["support_keys"])
        self.assertGreater(clues[0]["strength"], 0)

    def test_duplicates_and_sibling_senses_do_not_manufacture_evidence(self):
        rows = {"a": record("我坐電梯。", "tatoeba"), "b": record("我坐电梯。", "literary")}
        cases = {"one": case(rows, "電梯"), "two": case(rows, "电梯", "other sense")}
        sample = sample_documents(cases)
        self.assertEqual(len(sample), 1)
        self.assertEqual(sample[0].group, "电梯")
        self.assertEqual(association(sample[0], sample), [])
        self.assertEqual(sample_documents(dict(reversed(list(cases.items())))), sample)

    def test_source_sampling_is_capped_and_independent_of_input_order(self):
        rows = {str(i): record(f"电梯通往第{i}层。") for i in range(40)}
        forward = sample_documents({"one": case(rows)})
        reverse = sample_documents({"one": case(dict(reversed(list(rows.items()))))})
        self.assertEqual(len(forward), 25)
        self.assertEqual(forward, reverse)

    def test_common_background_word_does_not_get_a_positive_preference(self):
        query = Document("lift", "query", "a", ("今天",))
        sample = tuple(Document(group, group + str(i), source, ("今天",)) for group in ("lift", "shop") for i, source in enumerate(("a", "a", "b")))
        self.assertEqual(association(query, sample)[0]["strength"], 0)

    def test_original_content_defects_and_missing_english_are_preserved(self):
        row = record("电梯到了。")
        before = deepcopy(row)
        clues = [{"strength": 1.0}, {"strength": 0.9}]
        self.assertEqual(bonus_for(row, False, clues), 0.05)
        self.assertEqual(bonus_for(row, True, clues), 0)
        self.assertEqual(bonus_for({**row, "translation": ""}, False, clues), 0)
        self.assertEqual(bonus_for(row, False, []), 0)
        self.assertEqual(row, before)
        self.assertIn("通过", context_words("他通过考试了。", "考试"))
        self.assertNotIn("考试", context_words("他通过考试了。", "考试"))

    def test_visible_choices_retain_source_limit_and_translated_fallback(self):
        rows = {str(i): record(f"句子{i}", "tatoeba" if i < 5 else "general", "" if i < 16 else "English") for i in range(17)}
        selected = visible(list(rows), rows)
        self.assertEqual(len(selected), 12)
        self.assertEqual(selected[:3], ["0", "1", "2"])
        self.assertNotIn("3", selected)
        self.assertEqual(selected[-1], "16")
        self.assertEqual(visible(["0"], rows), ["0"])

    def test_unknown_shared_rows_cancel_but_missing_review_fails(self):
        cases = {"one": case({"a": record("电梯到了。"), "b": record("我坐电梯。")})}
        comparison = {"cases": {"one": {"baseline": {"visible": ["a", "b"]}, "proposed": {"visible": ["b", "a"]}}}}
        labels = {"one": {"a": {**label(), "alignment": "unknown"}, "b": label()}}
        result = evaluate(comparison, cases, labels)
        self.assertEqual(result["cases"]["one"]["usable"]["change"], [0, 0])
        self.assertFalse(result["diagnostic_pass"])
        del labels["one"]["b"]
        with self.assertRaisesRegex(ValueError, "Missing top-three"):
            evaluate(comparison, cases, labels)

    def test_more_teaching_examples_cannot_rescue_a_per_sense_usability_loss(self):
        cases, comparisons, labels = {}, {}, {}
        for i in range(14):
            cid = str(i)
            cases[cid] = {"split": "sense_control" if i >= 10 else "heldout"}
            comparisons[cid] = {"baseline": {"visible": ["a"]}, "proposed": {"visible": ["b"]}}
            labels[cid] = {"a": label("generic"), "b": label()}
        result = evaluate({"cases": comparisons}, cases, labels)
        self.assertTrue(result["diagnostic_pass"])
        self.assertFalse(result["release_qualified"])
        labels["13"]["b"]["alignment"] = "no"
        self.assertFalse(evaluate({"cases": comparisons}, cases, labels)["diagnostic_pass"])

    def test_review_requires_original_pair_sense_and_complete_ids(self):
        cases = {"one": case({"a": record("电梯到了。")})}
        sheet = {"one": {"form": "电梯", "sense": "elevator", "pos": "Noun", "siblings": [], "candidates": {"a": {"text": "电梯到了。", "translation": "Original translation"}}}}
        review = {"reviewer_type": "agent_reviewed", "review_input_sha256": "input", "rubric_sha256": "rubric", "cases": {"one": {"a": label()}}}
        self.assertEqual(import_review(sheet, review, "input", "rubric", cases), review["cases"])
        for key, value in (("sense", "wrong sense"), ("form", "商店"), ("candidates", {})):
            altered = deepcopy(sheet)
            altered["one"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                import_review(altered, review, "input", "rubric", cases)

    def test_protocol_rejects_changed_input_and_output_cannot_be_overwritten(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "input.json"
            write_once(path, {"a": 1})
            protocol = {"policy": POLICY, "hashes": {str(path): sha(path)}}
            verify_protocol(protocol)
            write_once(path, {"a": 1})
            with self.assertRaisesRegex(ValueError, "Frozen output differs"):
                write_once(path, {"a": 2})
            path.write_text("changed")
            with self.assertRaisesRegex(ValueError, "Changed frozen input"):
                verify_protocol(protocol)
