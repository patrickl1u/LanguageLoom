"""Offline pilot must retain provenance and omit cloze questions and placeholders."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from scripts.evaluation.beginner_corpus_pilot import Candidate, capture, fairy_tales, hsk_texts, sentences


class BeginnerCorpusPilotTests(unittest.TestCase):
    def test_only_original_complete_spans_are_used(self):
        self.assertEqual(list(sentences("OCR fragment\n我今天吃饭。这里是XXXXX。答案是____。\ntrailing fragment")), ["我今天吃饭。"])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cft.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("story", "1 ||| 我 今天 吃饭 。\n2 ||| 今天 XXXXX 。\n3 ||| 我 今天 吃饭 。 ||| query answer\n")
            rows = list(fairy_tales(path))
            self.assertEqual([c.text for c in rows], ["我今天吃饭。"])
            self.assertIn("line-1", rows[0].ref)

    def test_hsk_pilot_retains_level_and_path_and_excludes_harder_texts(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "hsk.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("教材/1级/第一课.txt", "我今天学习。")
                archive.writestr("教材/4级/第一课.txt", "我今天工作。")
            rows = list(hsk_texts(path))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].level, "1")
            self.assertIn("第一课.txt", rows[0].ref)

    def test_literal_candidates_are_deduplicated_and_bounded_without_sense_claims(self):
        candidates = [Candidate(f"我今天学习第{i}课。", "", f"source:{i}") for i in range(15)]
        candidates += [Candidate("我今天學習第0課。", "", "duplicate:0")]
        pools = capture(candidates)
        self.assertEqual(len(pools["学习"]), 10)
        self.assertEqual(pools["净土"], [])
        self.assertEqual(len({c.text for c in pools["学习"]}), 10)
