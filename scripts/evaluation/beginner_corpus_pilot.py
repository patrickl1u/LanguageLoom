"""Offline beginner corpus comparison; consumes pinned downloads, never fetches data.

Run with --input-dir containing hsk19.zip, hsk-sentences.csv, cft-cft.zip,
c3-c3-d-train.json, c3-c3-m-train.json and optional baseline.json. Output retains
original candidate references for manual review; it is not release evidence.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
import re
from typing import Iterable
import zipfile

from anki_builder_app.content.examples.beginner import (
    ChineseBeginnerExampleRanker, INITIAL_BEGINNER_POLICY, preliminary_score,
)
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.languages.chinese.script import to_simplified

TARGETS = (
    ("吃饭", "to eat a meal"), ("学习", "to study"), ("喜欢", "to like"),
    ("买", "to buy"), ("今天", "today"), ("工作", "to work"),
    ("只", "only (zhi3), not the classifier"),
    ("丑", "the second earthly branch, not ugly"),
    ("行", "okay/permissible (xing2), not a row or an industry"),
    ("牺牲", "to sacrifice"), ("蹑手蹑脚", "to tiptoe"),
    ("净土", "Buddhist Pure Land, not a figurative haven"),
)
_SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?][”’」』]*")


@dataclass(frozen=True)
class Candidate:
    text: str
    translation: str
    ref: str
    level: str = ""
    origin: str = ""


def sentences(text: str) -> Iterable[str]:
    """Extract complete spans; do not repair OCR, cloze blanks or broken quotes."""
    for match in _SENTENCE.finditer(text):
        sentence = match[0].strip()
        if sentence and not re.search(r"X{3,}|_{2,}|＿{2,}|\|\|\|", sentence):
            yield sentence


def hsk_texts(path: Path) -> Iterable[Candidate]:
    with zipfile.ZipFile(path) as archive:
        for entry in archive.infolist():
            if entry.is_dir() or not entry.filename.endswith(".txt"):
                continue
            name = entry.filename if entry.flag_bits & 0x800 else entry.filename.encode("cp437").decode("gb18030")
            level = re.search(r"/([1-3])级/", name)
            if level is None:
                continue
            for index, text in enumerate(sentences(archive.read(entry).decode("utf-8-sig"))):
                yield Candidate(text, "", f"hsk19:{name}#sentence-{index + 1}", level[1], "teaching-text")


def annotated(path: Path) -> Iterable[Candidate]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for number, row in enumerate(csv.DictReader(stream), start=2):
            if row["level"] not in {"1", "2", "3"}:
                continue
            yield Candidate(row["sentence"], row["translation"], f"hsk-annotated:row-{number}", row["level"], row["source"])


def fairy_tales(path: Path) -> Iterable[Candidate]:
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            for number, line in enumerate(archive.read(name).decode("utf-8-sig").splitlines(), start=1):
                parts = line.split(" ||| ")
                # A third column identifies the cloze query/answer, not passage text.
                if len(parts) != 2 or not parts[0].isdigit():
                    continue
                text = "".join(parts[1].split())
                for index, sentence in enumerate(sentences(text)):
                    yield Candidate(sentence, "", f"cft:{name}#line-{number}-span-{index + 1}", origin="fairy-tale")


def c3(path: Path) -> Iterable[Candidate]:
    for passage, _questions, identifier in json.loads(path.read_text(encoding="utf-8")):
        for turn, text in enumerate(passage):
            text = re.sub(r"^[男女][:：]", "", text)
            for index, sentence in enumerate(sentences(text)):
                yield Candidate(sentence, "", f"c3:{path.name}:{identifier}:turn-{turn}-span-{index + 1}", origin="dialogue" if "-d-" in path.name else "mixed-genre")


class NoFrequencyEvidence:
    def frequencies(self, terms: Iterable[str], *, deadline_monotonic: float) -> FrequencyLookupResult:
        return FrequencyLookupResult({}, "offline pilot: corpus token frequencies unavailable")


def capture(candidates: Iterable[Candidate]) -> dict[str, list[Candidate]]:
    """Keep at most ten distinct structurally ranked literal matches per target."""
    pools: dict[str, list[Candidate]] = {term: [] for term, _ in TARGETS}
    seen: dict[str, set[str]] = {term: set() for term, _ in TARGETS}
    for candidate in candidates:
        normalized = to_simplified(candidate.text)
        for term, _ in TARGETS:
            if term not in normalized or normalized in seen[term]:
                continue
            seen[term].add(normalized)
            rows = pools[term]
            rows.append(candidate)
            rows.sort(key=lambda c: (preliminary_score(c.text, c.translation, c.ref, INITIAL_BEGINNER_POLICY)[0],
                                     -preliminary_score(c.text, c.translation, c.ref, INITIAL_BEGINNER_POLICY)[1], c.ref))
            del rows[10:]
    return pools


def run(input_dir: Path) -> dict[str, object]:
    files = ["hsk19.zip", "hsk-sentences.csv", "cft-cft.zip", "c3-c3-d-train.json", "c3-c3-m-train.json"]
    sources = {
        "hsk19": capture(hsk_texts(input_dir / files[0])),
        "hsk-annotated": capture(annotated(input_dir / files[1])),
        "cft": capture(fairy_tales(input_dir / files[2])),
        "c3": capture((*c3(input_dir / files[3]), *c3(input_dir / files[4]))),
    }
    baseline = input_dir / "baseline.json"
    if baseline.exists():
        files.append("baseline.json")
        calls = json.loads(baseline.read_text())["calls"]
        sources["existing-corpus"] = {
            item["term"]: [Candidate(c["text"], c.get("translation", ""), f"existing-corpus:{i}", origin=c.get("source", ""))
                           for i, c in enumerate(item.get("response", {}).get("candidates", []))]
            for item in calls
        }
    neutral = ChineseBeginnerExampleRanker(NoFrequencyEvidence(), to_simplified, INITIAL_BEGINNER_POLICY)
    boosted = ChineseBeginnerExampleRanker(NoFrequencyEvidence(), to_simplified,
        replace(INITIAL_BEGINNER_POLICY, corpus_weight=0.1,
                corpus_priors=(("hsk19", 1.0), ("hsk-annotated", 0.75), ("cft", 0.5), ("c3", 0.5))))
    cases = []
    for term, sense in TARGETS:
        per_source = {}
        combined = []
        for source, pools in sources.items():
            rows = pools.get(term, [])
            ranking = neutral.rank(rows, target_forms=(term,), deadline_monotonic=float("inf"))
            per_source[source] = {"candidate_count": len(rows), "top_three": [asdict(rows[a.original_index]) for a in ranking[:3]]}
            combined.extend(rows)
        orders = {name: ranker.rank(combined, target_forms=(term,), deadline_monotonic=float("inf"))
                  for name, ranker in [("neutral", neutral), ("beginner_source_boost", boosted)]}
        cases.append({"term": term, "sense": sense, "sources": per_source,
                      "combined_top_three": {name: [asdict(combined[a.original_index]) for a in order[:3]] for name, order in orders.items()}})
    return {"frequency_evidence": "unavailable; structural/context ranking only",
            "sense_filter": "literal retrieval; manual target/sense review is required",
            "baseline": "bounded current corpus-service snapshot only; Tatoeba and full bot ranking are not replayed",
            "advanced": "runtime ordering is unchanged; no simulated source boost is applied to Advanced",
            "files_sha256": {name: hashlib.sha256((input_dir / name).read_bytes()).hexdigest() for name in files},
            "cases": cases}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(run(args.input_dir), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
