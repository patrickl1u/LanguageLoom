"""Frozen, networkless context-association experiment; no bot provider wiring."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import socket
import time

import jieba.posseg

from anki_builder_app.content.examples.beginner import (
    ChineseBeginnerExampleRanker, INITIAL_BEGINNER_POLICY,
)
from anki_builder_app.content.examples.beginner_occurrences import (
    beginner_occurrences, mask_beginner_occurrences,
)
from anki_builder_app.deck_content.positioning import WordFrequencyRepository
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    _ReusableSelectiveExampleCandidate, MAX_BEGINNER_TATOEBA_CHOICES,
)
from anki_builder_app.languages.chinese.script import to_simplified

POLICY = "beginner-context-association-trial-v1"
SOURCE_CAP = 25
MAX_BONUS = 0.05
DIMENSIONS = ("complete", "standalone", "natural", "sense", "alignment", "beginner")
RUBRIC = Path("docs/plans/beginner-example-review-rubric.md")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_once(path: Path, value) -> None:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if path.exists():
        if path.read_text(encoding="utf-8") != encoded:
            raise ValueError(f"Frozen output differs: {path.name}")
        return
    with path.open("x", encoding="utf-8") as handle:
        handle.write(encoded)


def normalized(text: str) -> str:
    return "".join(to_simplified(text).split())


def context_words(text: str, term: str) -> tuple[str, ...]:
    text = to_simplified(text)
    masked = mask_beginner_occurrences(text, beginner_occurrences(text, (to_simplified(term),)))
    return tuple(sorted({
        item.word for item in jieba.posseg.cut(masked, HMM=False)
        if re.fullmatch(r"[\u3400-\u9fff]+", item.word)
        and not item.flag.startswith(("r", "u", "nr"))
    }))


@dataclass(frozen=True)
class Document:
    group: str
    key: str
    source: str
    words: tuple[str, ...]


def sample_documents(cases: dict) -> tuple[Document, ...]:
    """One sentence counts once, including copies across sources/sibling senses."""
    unique: dict[tuple[str, str], Document] = {}
    for case in cases.values():
        term = case["batch"]["term"]
        group = normalized(term)
        for rid in case["variants"]["corrected"]["full_rank"]:
            row = case["records"][rid]
            key = normalized(row["text"])
            document = Document(group, key, row["source_filter"], context_words(row["text"], term))
            prior = unique.get((group, key))
            # Stable ownership prevents duplicated text manufacturing source support.
            if prior is None or document.source < prior.source:
                unique[group, key] = document
    buckets = defaultdict(list)
    for document in unique.values():
        buckets[document.group, document.source].append(document)
    chosen = []
    for bucket in sorted(buckets):
        chosen.extend(sorted(buckets[bucket], key=lambda d: (
            hashlib.sha256(d.key.encode()).hexdigest(), d.key,
        ))[:SOURCE_CAP])
    return tuple(chosen)


def association(document: Document, sample: tuple[Document, ...]) -> list[dict]:
    # Exclude the candidate's text even if it also occurs in another target pool.
    target = [d for d in sample if d.group == document.group and d.key != document.key]
    background = {d.key: d for d in sample if d.group != document.group and d.key != document.key}
    if not target or not background:
        return []
    clues = []
    for word in document.words:
        supporting = [d for d in target if word in d.words]
        sources = sorted({d.source for d in supporting})
        if len(supporting) < 3 or len(sources) < 2:
            continue
        other_count = sum(word in d.words for d in background.values())
        p_target = (len(supporting) + 1) / (len(target) + 2)
        p_other = (other_count + 1) / (len(background) + 2)
        strength = max(0.0, (p_target - p_other) / (p_target + p_other))
        clues.append({
            "word": word, "strength": strength, "support_sentences": len(supporting),
            "sources": sources, "support_keys": sorted(d.key for d in supporting),
            "target_sentences": len(target), "background_occurrences": other_count,
            "background_sentences": len(background),
        })
    return sorted(clues, key=lambda clue: (-clue["strength"], clue["word"]))


def bonus_for(row: dict, clear_defect: bool, clues: list[dict]) -> float:
    if clear_defect or not row["translation"].strip() or not clues:
        return 0.0
    return MAX_BONUS * clues[0]["strength"]


def visible(ids: list[str], records: dict) -> list[str]:
    eligible = []
    tatoeba = 0
    for rid in ids:
        if records[rid]["source_filter"] == "tatoeba":
            tatoeba += 1
            if tatoeba > MAX_BEGINNER_TATOEBA_CHOICES:
                continue
        eligible.append(rid)
    if len(eligible) > 12 and not any(records[rid]["translation"].strip() for rid in eligible[:12]):
        fallback = next((rid for rid in eligible[12:] if records[rid]["translation"].strip()), None)
        if fallback is not None:
            eligible.remove(fallback)
            eligible.insert(11, fallback)
    return eligible[:12]


def propose(cases: dict, ranker: ChineseBeginnerExampleRanker) -> dict:
    sample = sample_documents(cases)
    result = {"sample": [asdict(d) for d in sample], "cases": {}}
    for cid, case in cases.items():
        term = case["batch"]["term"]
        records = case["records"]
        ids = case["variants"]["corrected"]["full_rank"]
        pool = [_ReusableSelectiveExampleCandidate(**records[rid]) for rid in ids]
        assessments = ranker.rank(pool, target_forms=(term,), deadline_monotonic=time.monotonic() + 10)
        if [ids[a.original_index] for a in assessments] != ids:
            raise ValueError(f"Baseline rank mismatch: {cid}")
        if visible(ids, records) != case["variants"]["corrected"]["visible"]:
            raise ValueError(f"Baseline visible choices mismatch: {cid}")
        scored = {}
        for assessment in assessments:
            rid = ids[assessment.original_index]
            row = records[rid]
            document = Document(normalized(term), normalized(row["text"]), row["source_filter"], context_words(row["text"], term))
            clues = association(document, sample)
            bonus = bonus_for(row, assessment.clear_defect, clues)
            scored[rid] = {
                "original": row, "baseline": asdict(assessment), "clues": clues,
                "bonus": bonus, "score": assessment.score + bonus,
            }
        proposed = sorted(ids, key=lambda rid: (scored[rid]["baseline"]["clear_defect"], -scored[rid]["score"]))
        result["cases"][cid] = {
            "baseline": {"full_rank": ids, "visible": visible(ids, records)},
            "proposed": {"full_rank": proposed, "visible": visible(proposed, records)},
            "scored": scored,
        }
    return result


def verify_protocol(protocol: dict) -> None:
    if protocol["policy"] != POLICY:
        raise ValueError("Unknown association policy")
    for path, expected in protocol["hashes"].items():
        if sha(Path(path)) != expected:
            raise ValueError(f"Changed frozen input: {path}")


def import_review(sheet: dict, review: dict, sheet_sha: str, rubric_sha: str, cases: dict) -> dict:
    if review.get("reviewer_type") != "agent_reviewed" or review.get("review_input_sha256") != sheet_sha or review.get("rubric_sha256") != rubric_sha:
        raise ValueError("Review identity mismatch")
    if set(sheet) != set(review["cases"]):
        raise ValueError("Review case coverage mismatch")
    for cid, case in sheet.items():
        batch = cases[cid]["batch"]
        if any(case[key] != batch[batch_key] for key, batch_key in (("form", "term"), ("sense", "sense"), ("pos", "pos"), ("siblings", "siblings"))):
            raise ValueError("Review sense context mismatch")
        labels = review["cases"][cid]
        if set(labels) != set(case["candidates"]):
            raise ValueError("Review candidate coverage mismatch")
        for rid, pair in case["candidates"].items():
            if pair != {key: cases[cid]["records"][rid][key] for key in ("text", "translation")}:
                raise ValueError("Review sentence mismatch")
            label = labels[rid]
            if any(label.get(key) not in ("yes", "no", "unknown") for key in DIMENSIONS) or label.get("teaching_context") not in ("useful", "generic", "unknown") or not str(label.get("rationale", "")).strip():
                raise ValueError("Invalid review verdict")
            if not pair["translation"].strip() and label["alignment"] != "unknown":
                raise ValueError("Missing English requires unknown alignment")
    return review["cases"]


def quality(label: dict, teaching: bool = False) -> tuple[int, int]:
    verdicts = [label[key] for key in DIMENSIONS]
    if teaching:
        verdicts.append({"useful": "yes", "generic": "no", "unknown": "unknown"}[label["teaching_context"]])
    return (0, 0) if "no" in verdicts else (0, 1) if "unknown" in verdicts else (1, 1)


def errors(label: dict) -> tuple[int, int]:
    values = [label[key] for key in ("sense", "alignment")]
    return (1, 1) if "no" in values else (0, 1) if "unknown" in values else (0, 0)


def difference(after: list[str], before: list[str], labels: dict, predicate) -> list[int]:
    weights = Counter(after)
    weights.subtract(before)
    low = high = 0
    for rid, count in weights.items():
        lo, hi = predicate(labels[rid])
        low += count * (lo if count >= 0 else hi)
        high += count * (hi if count >= 0 else lo)
    return [low, high]


def evaluate(comparison: dict, cases: dict, labels: dict) -> dict:
    if set(comparison["cases"]) != set(cases):
        raise ValueError("Comparison case coverage mismatch")
    report = {"cases": {}}
    gains = 0
    nonregression = True
    for cid, case in comparison["cases"].items():
        rows = labels.get(cid, {})
        before, after = (case[key]["visible"][:3] for key in ("baseline", "proposed"))
        if not set(before + after).issubset(rows):
            raise ValueError(f"Missing top-three judgments: {cid}")
        result = {}
        for metric, predicate in (("usable", quality), ("teaching_usable", lambda x: quality(x, True)), ("meaning_alignment_errors", errors)):
            result[metric] = {
                "baseline": [sum(predicate(rows[rid])[i] for rid in before) for i in (0, 1)],
                "proposed": [sum(predicate(rows[rid])[i] for rid in after) for i in (0, 1)],
                "change": difference(after, before, rows, predicate),
            }
        result["visible_twelve"] = {}
        for name in ("baseline", "proposed"):
            ids = case[name]["visible"]
            judged = [rid for rid in ids if rid in rows]
            result["visible_twelve"][name] = {
                "available": len(ids), "unreviewed": len(ids) - len(judged),
                "known_teaching_usable": sum(quality(rows[rid], True)[0] for rid in judged),
            }
        gains += cases[cid]["split"] != "sense_control" and result["teaching_usable"]["change"][0] > 0
        nonregression &= result["usable"]["change"][0] >= 0 and result["meaning_alignment_errors"]["change"][1] <= 0
        report["cases"][cid] = result
    complete = len(cases) == 14 and sum(c["split"] == "sense_control" for c in cases.values()) == 4
    report.update(everyday_senses_improved=gains, all_cases_nonregression=nonregression, diagnostic_pass=complete and gains >= 3 and nonregression, release_qualified=False)
    return report


def freeze(saved: Path, frequency_db: Path, output: Path) -> None:
    prior = read(saved / "protocol.json")
    paths = [Path(path).resolve() for path in prior["source_hashes"]]
    for path in paths:
        if sha(path) != prior["source_hashes"][str(path.relative_to(Path.cwd()))]:
            raise ValueError(f"Previous source changed: {path}")
    if sha(saved / "prepared.json") != prior["input_hashes"]["prepared.json"]:
        raise ValueError("Previous prepared input changed")
    paths.extend([Path(__file__).resolve(), saved / "prepared.json", saved / "protocol.json", frequency_db,
                  Path("anki_builder_app/deck_content/workflows/selective_add_examples.py").resolve()])
    with jieba.get_dict_file() as dictionary:
        paths.append(Path(dictionary.name).resolve())
    for name in ("review-input.json", "independent-review.json", "supplemental-review-input.json", "independent-supplemental-review.json"):
        paths.append(saved / name)
    protocol = {
        "policy": POLICY, "source_cap": SOURCE_CAP, "max_bonus": MAX_BONUS,
        "support": "3 other distinct sentences across 2 source_filter families; exclude candidate text globally",
        "association": "max(0, (p_target-p_other)/(p_target+p_other)); add-one smoothed sentence frequencies",
        "duplicate_owner": "normalized Chinese; lexicographically first source; merge sibling senses by normalized term",
        "background": "unique normalized sentences from sampled other term groups",
        "quality_gate": "3 of 10 everyday senses improve confirmed teaching-usable top3; all 14 senses preserve usable counts and meaning/alignment errors; unknown cannot pass",
        "limits": "one configuration; 60 minute total cap; no model/network/application changes",
        "prepared": str(saved / "prepared.json"), "frequency_db": str(frequency_db),
        "tokenizer": f"jieba {jieba.__version__}; HMM=False; discard r*, u*, nr* and non-Han tokens",
        "hashes": {str(path): sha(path) for path in paths},
    }
    write_once(output / "protocol.json", protocol)


def retained_labels(protocol: dict, cases: dict) -> dict:
    saved = Path(protocol["prepared"]).parent
    labels = {}
    for sheet_name, review_name in (("review-input.json", "independent-review.json"), ("supplemental-review-input.json", "independent-supplemental-review.json")):
        rows = import_review(read(saved / sheet_name), read(saved / review_name), sha(saved / sheet_name), sha(RUBRIC), cases)
        for cid, values in rows.items():
            for rid, label in values.items():
                if rid in labels.get(cid, {}) and labels[cid][rid] != label:
                    raise ValueError("Conflicting retained review")
                labels.setdefault(cid, {})[rid] = label
    return labels


def review_input(comparison: dict, cases: dict, labels: dict) -> dict:
    sheet = {}
    for cid, case in comparison["cases"].items():
        before, after = (case[key]["visible"] for key in ("baseline", "proposed"))
        required = set(before[:3] + after[:3]).union(set(after) - set(before))
        missing = sorted(required - labels.get(cid, {}).keys())
        if missing:
            batch = cases[cid]["batch"]
            sheet[cid] = {
                "form": batch["term"], "sense": batch["sense"], "pos": batch["pos"], "siblings": batch["siblings"],
                "candidates": {rid: {key: cases[cid]["records"][rid][key] for key in ("text", "translation")} for rid in missing},
            }
    return sheet


def deny_network(*args, **kwargs):
    raise RuntimeError("Network forbidden in association trial")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "score", "review-input", "evaluate"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--saved-run", type=Path)
    parser.add_argument("--frequency-db", type=Path)
    args = parser.parse_args()
    socket.socket.connect = deny_network
    socket.create_connection = deny_network
    args.output.mkdir(parents=True, exist_ok=True)
    if args.action == "freeze":
        if args.saved_run is None or args.frequency_db is None:
            parser.error("freeze requires --saved-run and --frequency-db")
        freeze(args.saved_run.resolve(), args.frequency_db.resolve(), args.output)
    else:
        protocol = read(args.output / "protocol.json")
        verify_protocol(protocol)
        cases = read(Path(protocol["prepared"]))
        if args.action == "score":
            ranker = ChineseBeginnerExampleRanker(WordFrequencyRepository(Path(protocol["frequency_db"])), to_simplified, INITIAL_BEGINNER_POLICY)
            result = propose(cases, ranker)
            result["protocol_sha256"] = sha(args.output / "protocol.json")
            write_once(args.output / "comparison.json", result)
            print(f"Reproduced and scored {len(result['cases'])} cases")
        else:
            comparison = read(args.output / "comparison.json")
            if comparison["protocol_sha256"] != sha(args.output / "protocol.json"):
                raise ValueError("Comparison protocol mismatch")
            labels = retained_labels(protocol, cases)
            sheet = review_input(comparison, cases, labels)
            write_once(args.output / "review-input.json", sheet)
            binding = {"comparison_sha256": sha(args.output / "comparison.json"), "review_input_sha256": sha(args.output / "review-input.json")}
            write_once(args.output / "review-binding.json", binding)
            if args.action == "review-input":
                print(f"Unreviewed pairs: {sum(len(c['candidates']) for c in sheet.values())}")
                return
            if sheet:
                new = import_review(sheet, read(args.output / "independent-review.json"), binding["review_input_sha256"], sha(RUBRIC), cases)
                for cid, rows in new.items():
                    labels.setdefault(cid, {}).update(rows)
            result = evaluate(comparison, cases, labels)
            result["hashes"] = {**binding, "protocol_sha256": sha(args.output / "protocol.json")}
            if sheet:
                result["hashes"]["independent_review_sha256"] = sha(args.output / "independent-review.json")
            write_once(args.output / "result.json", result)
            print(json.dumps({key: value for key, value in result.items() if key != "cases"}, indent=2))


if __name__ == "__main__":
    main()
