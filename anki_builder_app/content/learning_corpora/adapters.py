"""Local-only readers; never import questions, answer keys or reconstructed text."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterator
from pathlib import Path
import re
import zipfile

from anki_builder_app.content.examples.beginner import sentence_signals

from .models import LearningSentence

_SPAN = re.compile(r"[^。！？!?\n]+[。！？!?][”’」』]*")
_BLANK = re.compile(r"X{3,}|_{2,}|＿{2,}|\|\|\||[（(]\s*[）)]")
_SPEAKER = re.compile(r"^(?:[A-Da-d男女]|小[\u3400-\u9fff]{1,2})\s*[:：]\s*")


def _balanced(text: str) -> bool:
    pairs = {"“": "”", "‘": "’", "「": "」", "『": "』", "（": "）", "(": ")"}
    stack: list[str] = []
    for char in text:
        if char in pairs:
            stack.append(pairs[char])
        elif char in pairs.values() and (not stack or stack.pop() != char):
            return False
    return not stack


def sentence_spans(text: str) -> Iterator[str]:
    for match in _SPAN.finditer(text):
        value = match[0].strip()
        # Extraction is conservative: never synthesize punctuation or fill blanks.
        if (
            3 <= len(value) <= 90
            and re.search(r"[\u3400-\u9fff]", value)
            and not _BLANK.search(value)
            and not re.search(r"[:：]|^[，,；;、]|^\d+[.、]", value)
            and not sentence_signals(value, "").clear_defect
            and _balanced(value)
        ):
            yield value


def read_hsk19(path: Path) -> Iterator[LearningSentence]:
    with zipfile.ZipFile(path) as archive:
        for entry in sorted(archive.infolist(), key=lambda item: item.filename):
            if entry.is_dir() or not entry.filename.endswith(".txt"):
                continue
            name = entry.filename
            if not entry.flag_bits & 0x800:
                name = name.encode("cp437").decode("gb18030")
            levels = [match[1].replace("–", "-") for part in name.split("/")[:-1]
                      if (match := re.fullmatch(r"(?:.*[（(])?([1-9](?:[-–][1-9])?)级[）)]?", part))]
            # A specific child level takes precedence over its broader parent range.
            level = next((value for value in reversed(levels) if "-" not in value), levels[-1] if levels else "")
            for line_number, original in enumerate(archive.read(entry).decode("utf-8-sig").splitlines(), 1):
                prepared = _SPEAKER.sub("", original.strip())
                for span, text in enumerate(sentence_spans(prepared), 1):
                    yield LearningSentence(
                        "hsk19", text, "", f"{name}#line-{line_number}-span-{span}",
                        original, level, "teaching-text",
                        "speaker prefix removal; sentence extraction" if prepared != original.strip() else "sentence extraction",
                    )


def read_annotated(path: Path) -> Iterator[LearningSentence]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for number, row in enumerate(csv.DictReader(stream), 2):
            if row["level"] not in {"1", "2", "3"}:
                continue
            text = row["sentence"].strip()
            if list(sentence_spans(text)) != [text]:
                continue
            yield LearningSentence(
                "hsk-annotated", text, row["translation"], f"sentences.csv#row-{number}",
                row["sentence"], row["level"], row["source"], "trim whitespace",
            )


def read_cft(path: Path) -> Iterator[LearningSentence]:
    with zipfile.ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            if not name.endswith((".human", ".auto")):
                continue
            for number, line in enumerate(archive.read(name).decode("utf-8-sig").splitlines(), 1):
                parts = line.split(" ||| ")
                if len(parts) != 2 or not parts[0].isdigit():
                    continue
                prepared = "".join(parts[1].split())
                for span, text in enumerate(sentence_spans(prepared), 1):
                    yield LearningSentence(
                        "cft", text, "", f"{name}#line-{number}-span-{span}", parts[1],
                        origin="fairy-tale", preparation="remove segmentation spaces; sentence extraction",
                    )


def read_c3(path: Path) -> Iterator[LearningSentence]:
    for passage, _questions, identifier in json.loads(path.read_text(encoding="utf-8-sig")):
        for turn, original in enumerate(passage):
            prepared = _SPEAKER.sub("", original.strip())
            for span, text in enumerate(sentence_spans(prepared), 1):
                yield LearningSentence(
                    "c3", text, "", f"{path.name}:{identifier}:turn-{turn}-span-{span}", original,
                    origin="dialogue" if "-d-" in path.name else "mixed-genre",
                    preparation="speaker prefix removal; sentence extraction",
                )
