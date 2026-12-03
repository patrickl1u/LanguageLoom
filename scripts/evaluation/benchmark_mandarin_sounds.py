"""Offline constructed-case comparison; never measures learner error probabilities.

Run with a local public CC-CEDICT file. The frozen baseline scorer is loaded from
this repository's Git history, not copied into the application. Compare the
actual five-item shortlists separately from complete word/reading ranks.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from contextlib import redirect_stdout
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
from types import ModuleType
from typing import Any

from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.sound_search import (
    MandarinSoundIndex,
    MandarinSoundSearch,
    SoundQuery,
)
from anki_builder_app.content.dictionaries.kaikki import (
    ChineseKaikkiSource,
    KaikkiSettings,
)
from anki_builder_app.deck_content.positioning import (
    FrequencyLookupResult,
    WordFrequencyRepository,
)
from anki_builder_app.languages import PronunciationOption
from anki_builder_app.languages.chinese.phonetics import parse_pinyin


BASELINE = "7a253880b27d8fbebe8c05f5740369fb81683388"
# Constructed contrasts with public dictionary targets, not observed word errors.
CASES = (
    ("retroflex + tone", "zou4", "粥", "zhou1"),
    ("retroflex", "cao3", "吵", "chao3"),
    ("retroflex", "san1", "山", "shan1"),
    ("aspiration", "bao1", "拋", "pao1"),
    ("aspiration", "du4", "兔", "tu4"),
    ("aspiration", "ge1", "科", "ke1"),
    ("aspiration", "ji1", "七", "qi1"),
    ("nasal/lateral", "nao3", "老", "lao3"),
    ("nasal ending", "jin1", "京", "jing1"),
    ("nasal ending", "ban1", "幫", "bang1"),
    ("rounding/backness", "lu4", "綠", "lv4"),
    ("tone", "mai3", "埋", "mai2"),
    ("nasal place", "ma3", "哪", "na3"),
    ("stop place", "bao1", "刀", "dao1"),
    ("bilabial/labiodental", "ba1", "發", "fa1"),
    ("affricate/fricative", "ji1", "西", "xi1"),
    ("rounding", "li4", "綠", "lv4"),
    ("glide", "liang2", "狼", "lang2"),
    ("apical vowel", "zhi4", "字", "zi4"),
)

# Complete inputs to citation resolution. The UI's missing-definition trigger
# is tested by its owner; absence here is a controlled fixture, not a live 404.
MISSING_INPUTS = (
    ("稀反", "稀飯", "xi1 fan4"),
    ("吸番", "稀飯", "xi1 fan4"),
    ("升音", "聲音", "sheng1 yin1"),
    ("包紙", "包子", "bao1 zi5"),
)

# Different words from the rule-development fixtures. Do not tune the chart to
# their ranks. These remain constructed probes, not a labelled listener corpus.
HELD_OUT_CASES = (
    ("nasal + tone", "an1", "昂", "ang2"),
    ("nasal ending", "fen1", "風", "feng1"),
    ("nasal ending", "xin1", "星", "xing1"),
    ("nasal/lateral", "nan2", "藍", "lan2"),
    ("aspiration", "tu2", "讀", "du2"),
    ("aspiration", "kuo3", "果", "guo3"),
    ("aspiration", "jie4", "切", "qie4"),
    ("retroflex", "suo1", "說", "shuo1"),
    ("high vowel", "lu3", "旅", "lv3"),
    ("nasal ending", "min2", "明", "ming2"),
    ("affricate/fricative", "qiang1", "香", "xiang1"),
    ("nasal/lateral", "lang2", "囊", "nang2"),
)
HARD_NEGATIVES = (
    ("yu3", "zhou1"),
    ("yu4", "zhou1"),
    ("ma1", "qi1"),
    ("shen1", "zhang1"),
    ("gou3", "gong1"),
    ("niu2 nang4", "liu2 lang4"),
)


class OfflineDictionaryHttp:
    def execute(self, request):
        raise AssertionError("Offline benchmark must not fetch Kaikki or use a network")


class OfflineFrequency:
    def frequencies(self, terms: Iterable[str]) -> FrequencyLookupResult:
        return FrequencyLookupResult({}, "offline benchmark")


def summarize(ranks: list[int | None]) -> dict[str, float]:
    count = len(ranks)
    return {
        "recall_at_5": sum(r is not None and r <= 5 for r in ranks) / count,
        "recall_at_10": sum(r is not None and r <= 10 for r in ranks) / count,
        "mrr": sum(1 / r for r in ranks if r is not None) / count,
    }


def visible_metrics(rows: list[dict]) -> dict[str, float]:
    return summarize([r["visible_target_rank"] for r in rows])


def _baseline_module(name: str, path: str) -> ModuleType:
    source = subprocess.run(
        ["git", "show", f"{BASELINE}:{path}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    baseline = ModuleType(name)
    sys.modules[baseline.__name__] = baseline
    exec(compile(source, f"{BASELINE}:{path}", "exec"), baseline.__dict__)
    return baseline


def benchmark(dictionary: Path, samples: int, frequency_db: Path | None = None) -> dict:
    phonetics = _baseline_module(
        "_sound_baseline_phonetics", "anki_builder_app/languages/chinese/phonetics.py"
    )
    baseline = _baseline_module(
        "_sound_baseline_search",
        "anki_builder_app/content/dictionaries/sound_search.py",
    )
    baseline.parse_pinyin = phonetics.parse_pinyin
    baseline.sound_distance = phonetics.sound_distance
    reports = {}
    for name, search_type, index_type, parse in (
        (
            "baseline",
            baseline.MandarinSoundSearch,
            baseline.MandarinSoundIndex,
            phonetics.parse_pinyin,
        ),
        ("inline", MandarinSoundSearch, MandarinSoundIndex, parse_pinyin),
    ):
        frequencies = (
            WordFrequencyRepository(frequency_db)
            if frequency_db
            else OfflineFrequency()
        )
        if frequency_db and frequencies.frequencies(["的"]).unavailable_reason:
            raise ValueError("Requested public frequency snapshot is unavailable")
        search = search_type(
            index_type(CedictSource(dictionary)),
            frequencies,
            ChineseKaikkiSource(KaikkiSettings(True, 1), OfflineDictionaryHttp()),
        )

        def query(heard, *, term="", search=search, parse=parse):
            return search.search(
                term,
                query=search.resolve_query(term, entries=())
                if term
                else SoundQuery(
                    PronunciationOption(heard),
                    parse(heard, omitted_tone=5),
                    "Benchmark citation input",
                ),
            )

        rows: list[dict[str, Any]] = []
        with redirect_stdout(sys.stderr):
            started = time.perf_counter()
            query(CASES[0][1])
            cold = time.perf_counter() - started
            for case_index, (family, heard, target, target_pinyin) in enumerate(
                CASES + HELD_OUT_CASES
            ):
                target_reading = parse(target_pinyin, omitted_tone=5)
                attested = any(
                    w.traditional == target
                    for w in search.index.groups(len(target_reading)).get(
                        target_reading, ()
                    )
                )
                timings = []
                for _ in range(samples):
                    started = time.perf_counter()
                    result = query(heard)
                    timings.append(time.perf_counter() - started)
                words = [(c.word, c.reading) for c in result.candidates]
                visible = result.suggestions
                rank = next(
                    (
                        i
                        for i, (w, reading) in enumerate(words, 1)
                        if w.traditional == target and reading == target_reading
                    ),
                    None,
                )
                rows.append(
                    {
                        "family": family,
                        "case_set": "rule illustrations"
                        if case_index < len(CASES)
                        else "held out",
                        "heard": heard,
                        "target": target,
                        "target_reading": target_pinyin,
                        "attested": attested,
                        "rank": rank,
                        "visible_target_rank": next(
                            (
                                i
                                for i, c in enumerate(visible, 1)
                                if c.word.traditional == target
                                and c.reading == target_reading
                            ),
                            None,
                        ),
                        "top_five": [
                            {"word": c.word.traditional, "pinyin": c.word.pinyin}
                            for c in visible
                        ],
                        "word_readings": len(words),
                        "duplicate_spellings": len(visible)
                        - len({c.word.simplified for c in visible}),
                        "warm_median_ms": statistics.median(timings) * 1000,
                        "warm_max_ms": max(timings) * 1000,
                    }
                )
            missing_rows = []
            for term, target, target_pinyin in MISSING_INPUTS:
                started = time.perf_counter()
                result = query("", term=term)
                missing_rows.append(
                    {
                        "input": term,
                        "query": result.query.pronunciation.value
                        if result.query
                        else None,
                        "query_source": result.query.source if result.query else None,
                        "target": target,
                        "visible_target_rank": next(
                            (
                                i
                                for i, c in enumerate(result.suggestions, 1)
                                if c.word.traditional == target
                                and c.reading == parse(target_pinyin)
                            ),
                            None,
                        ),
                        "top_five": [
                            {
                                "word": c.word.traditional,
                                "pinyin": c.word.pinyin,
                                "definitions": c.word.definitions,
                            }
                            for c in result.suggestions
                        ],
                        "milliseconds": (time.perf_counter() - started) * 1000,
                    }
                )
        ranks = [row["rank"] for row in rows]
        reports[name] = {
            "cold_seconds": cold,
            "attested_cases": sum(row["attested"] for row in rows),
            "metrics": summarize(ranks),
            "visible_metrics": visible_metrics(rows),
            "held_out_visible_metrics": visible_metrics(
                [r for r in rows if r["case_set"] == "held out"]
            ),
            "visible_recall_at_5": sum(
                r["visible_target_rank"] is not None for r in rows
            )
            / len(rows),
            "held_out_visible_recall_at_5": sum(
                r["visible_target_rank"] is not None
                for r in rows
                if r["case_set"] == "held out"
            )
            / len(HELD_OUT_CASES),
            "hard_negatives": [
                {
                    "query": a,
                    "rejected_reading": b,
                    "excluded": not any(
                        c.reading == parse(b) for c in query(a).candidates
                    ),
                }
                for a, b in HARD_NEGATIVES
            ],
            "cases": rows,
            "missing_definition_cases": missing_rows,
        }
    return {
        "baseline_source": BASELINE,
        "dictionary_sha256": hashlib.sha256(dictionary.read_bytes()).hexdigest(),
        "samples_per_query": samples,
        "frequency": {
            "mode": "public corpus snapshot" if frequency_db else "unavailable",
            "sha256": hashlib.sha256(frequency_db.read_bytes()).hexdigest()
            if frequency_db
            else None,
        },
        "cases_kind": "constructed, not listening observations",
        "held_out_nonregression": all(
            reports["inline"]["held_out_visible_metrics"][metric]
            >= reports["baseline"]["held_out_visible_metrics"][metric]
            for metric in ("recall_at_5", "mrr")
        ),
        "results": reports,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dictionary", type=Path)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--frequency-db", type=Path, help="Read-only public corpus frequency snapshot"
    )
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("samples must be positive")
    report = json.dumps(
        benchmark(args.dictionary, args.samples, args.frequency_db),
        ensure_ascii=False,
        indent=2,
    )
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
    else:
        print(report)


if __name__ == "__main__":
    main()
