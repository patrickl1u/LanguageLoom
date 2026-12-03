"""The four formats preserve passages and provenance, never answer-key content."""

import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from anki_builder_app.content.learning_corpora.adapters import (
    read_annotated, read_c3, read_cft, read_hsk19, sentence_spans,
)


class LearningCorpusAdapterTests(unittest.TestCase):
    def test_hsk_text_retains_original_speaker_and_combined_level_range(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "hsk.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("教材/初级（1-3级）/2级/lesson.txt", "A：我喜欢学习中文。\n请把XXXXX填完整。\n短语")
                archive.writestr("教材/高级（7-9级）/other.txt", "他每天都学习中文。")
            rows = list(read_hsk19(path))
            self.assertEqual([row.text for row in rows], ["我喜欢学习中文。", "他每天都学习中文。"])
            self.assertEqual([row.level for row in rows], ["2", "7-9"])
            self.assertEqual(rows[0].original, "A：我喜欢学习中文。")
            self.assertIn("教材/初级（1-3级）/2级/lesson.txt#line-1", rows[0].ref)
            self.assertIn("speaker prefix removal", rows[0].preparation)

    def test_annotated_preserves_origin_and_translation_but_restricts_to_low_labels(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sentences.csv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=("sentence", "translation", "level", "source"))
                writer.writeheader()
                for level in ("2", "7"):
                    writer.writerow(dict(sentence="我喜欢学习中文。", translation="I like learning Chinese.", level=level, source="Tatoeba"))
            rows = list(read_annotated(path))
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0].origin, rows[0].translation, rows[0].level), ("Tatoeba", "I like learning Chinese.", "2"))
            self.assertIn("row-2", rows[0].ref)

    def test_cft_uses_only_passages_and_never_reconstructs_masks_from_answers(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cft.zip"
            original = "我 喜欢 学习 中文 。"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("cft/cft.test.human", f"1 ||| {original}\n2 ||| 我 喜欢 XXXXX 。\n3 ||| 我 喜欢 XXXXX 。 ||| 学习中文\n")
                archive.writestr("README.txt", "1 ||| 不能导入说明。")
            rows = list(read_cft(path))
            self.assertEqual([row.text for row in rows], ["我喜欢学习中文。"])
            self.assertEqual((rows[0].original, rows[0].level), (original, ""))

    def test_c3_discards_questions_and_choices_and_keeps_dialogue_turn_reference(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "c3-d-train.json"
            path.write_text(json.dumps([[["男：我喜欢学习中文。", "女：我喜欢____。"], [{"question": "他在哪里学习中文？", "choice": ["学校"], "answer": "学校"}], "dialogue-1"]]), encoding="utf-8")
            rows = list(read_c3(path))
            self.assertEqual([row.text for row in rows], ["我喜欢学习中文。"])
            self.assertEqual(rows[0].original, "男：我喜欢学习中文。")
            self.assertIn("dialogue-1:turn-0", rows[0].ref)

    def test_rejects_broken_order_cloze_fragments_and_headings_without_repair(self):
        for text in ("”“我喜欢学习。", "“我喜欢学习。", "我喜欢_____。", "我喜欢（ ）。", "作者：我喜欢学习。", "我喜欢学习", "，我喜欢学习。"):
            with self.subTest(text=text):
                self.assertEqual(list(sentence_spans(text)), [])
        self.assertEqual(list(sentence_spans("“我喜欢学习。”")), ["“我喜欢学习。”"])
        self.assertEqual(list(sentence_spans("我吃饭。")), ["我吃饭。"])


if __name__ == "__main__":
    unittest.main()
