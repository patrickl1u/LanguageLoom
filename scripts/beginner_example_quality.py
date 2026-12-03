"""Reproducible, network-free Beginner pilot. No application integration.

Run with python -m scripts.beginner_example_quality --output report.json.
Recorded public excerpts and constructed controls are deliberately distinguished.
"""

from __future__ import annotations

from anki_builder_app.content.examples.beginner_tatoeba import BeginnerCandidateResult
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy

import argparse
import asyncio
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from types import SimpleNamespace

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleSourceRegistry,
    CorpusSourcePolicy,
)
from anki_builder_app.content.examples.readability import (
    ChineseReadabilityRanker,
    chinese_beginner_fit,
)
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveSenseOption,
)
from scripts.beginner_example_review import (
    ReviewBatch,
    ReviewCandidate,
    ReviewOutcome,
    ReviewScheduler,
)

FIXTURE = (
    Path(__file__).resolve().parents[1] / "tests/fixtures/beginner_examples/cases.json"
)
SOURCES = ("general", "literary", "zhwiki", "mnbvc", "wmt")
HAN = re.compile(r"[\u3400-\u9fff]")
LATIN = re.compile(r"[A-Za-z]")
METADATA = re.compile(
    r"博客|部落格|字幕|译者|譯者|翻译由|翻譯由|英文翻译|英文翻譯|网站|網站|https?://|\bMV\b"
)


@dataclass(frozen=True)
class Candidate:
    id: str
    text: str
    translation: str
    source: str
    ref: str
    provenance: str

    def review_candidate(self) -> ReviewCandidate:
        return ReviewCandidate(
            self.id, self.text, self.translation, self.source, self.ref
        )


@dataclass(frozen=True)
class Selection:
    candidate: Candidate
    warnings: tuple[str, ...]
    preferred: bool


@dataclass(frozen=True)
class Case:
    id: str
    term: str
    forms: tuple[str, ...]
    sense: str
    siblings: tuple[str, ...]
    release: str
    candidates: tuple[Candidate, ...]
    gold: dict[str, dict[str, str]]
    frequency_counts: dict[str, int] | None
    tatoeba_status: str


def load_cases(path: Path = FIXTURE) -> tuple[Case, ...]:
    data = json.loads(path.read_text(encoding="utf-8"))
    result = []
    for raw in data["cases"]:
        pool = data["pools"][raw["pool"]]
        rows = tuple(Candidate(**item) for item in pool["candidates"])
        if len({row.id for row in rows}) != len(rows) or any(
            row.source not in SOURCES for row in rows
        ):
            raise ValueError("Invalid fixture IDs or sources")
        result.append(
            Case(
                raw["id"],
                raw["term"],
                tuple(raw["forms"]),
                raw["sense"],
                tuple(raw["siblings"]),
                pool["release"],
                rows,
                raw["gold"],
                pool["frequency_counts"],
                pool["tatoeba_status"],
            )
        )
    return tuple(result)


def unique(rows):
    seen = set()
    result = []
    for row in rows:
        if row.text.strip() and row.text.strip() not in seen:
            seen.add(row.text.strip())
            result.append(row)
    return result


def source_order(rows):
    return sorted(rows, key=lambda row: SOURCES.index(row.source))


def balanced_pool(case: Case) -> list[Candidate]:
    """Six per source, then unused capacity from the captured pool; no drops.

    Backfill matters for sparse/single-source pools. A future live design would
    need an explicit bounded retrieval contract for these overflow candidates.
    """
    ordered = unique(source_order(case.candidates))
    selected = []
    for source in SOURCES:
        selected.extend([row for row in ordered if row.source == source][:6])
    ids = {row.id for row in selected}
    selected.extend(row for row in ordered if row.id not in ids)
    return selected[:30]


class FixtureFrequencies:
    def __init__(self, counts):
        self.counts = counts

    def frequencies(self, terms, *, deadline_monotonic):
        return FrequencyLookupResult(
            self.counts or {}, "not captured" if self.counts is None else ""
        )


class ReplayCorpus:
    def __init__(self, case: Case):
        self.case = case
        self.queries = []

    def lookup(self, query):
        self.queries.append(query)
        rows = unique(source_order(self.case.candidates))[: query.max_results]
        return CorpusExampleLookupResult(
            tuple(
                CorpusExampleCandidate(
                    text=row.text,
                    translation=row.translation,
                    source=row.source,
                    source_id=row.source,
                    lookup_term=self.case.term,
                    example_source=row.source,
                    example_flag="",
                    source_type="fixture",
                    latency_class="sync",
                    ref=row.ref,
                )
                for row in rows
            ),
            (),
            self.case.release,
        )


class NoDictionaryEvidence:
    def records(self, term: str) -> list[dict]:
        return []


class NoTatoeba:
    def find(self, **kwargs):
        return None

    def find_candidates(self, *, term: str, pos: str, preserve_script_distinctions: bool, deadline_monotonic: float):
        return BeginnerCandidateResult((), "complete")


class NoGeneration:
    def generate_examples(self, task):
        raise AssertionError("Pilot must never generate replacement examples")


def baseline(case: Case, difficulty: str) -> tuple[list[Selection], int]:
    """Frozen pre-selector Beginner reference; Advanced uses the live workflow.

    Both use fixture ports, not real indexed retrieval. The separate selector
    benchmark owns end-to-end SQLite replay of the new policy.
    """
    if difficulty == "beginner":
        rows = unique(source_order(case.candidates))[:30]
        order = ChineseReadabilityRanker(FixtureFrequencies(case.frequency_counts)).rank(
            [row.text for row in rows], target_forms=case.forms,
            deadline_monotonic=float("inf"),
        )
        return [Selection(rows[item.original_index],
                          () if item.beginner_fit else ("Best available — this example may be harder than Beginner.",),
                          item.beginner_fit) for item in order[:12]], 30
    corpus = ReplayCorpus(case)
    language = SimpleNamespace(
        pack_id="chinese",
        example_lookup_terms=lambda primary, secondary, term: list(case.forms)
    )
    option = SelectiveSenseOption(
        "sense", 0, 1, "noun", "Noun", case.sense, "fixture", "", (), "key", "key|1"
    )
    preview = SelectiveAddPreview(
        case.term,
        case.term,
        case.forms[0],
        case.forms[-1],
        case.term,
        (),
        (case.sense,),
        "",
        (),
        (),
        "",
        (option,),
    )
    registry = CorpusExampleSourceRegistry(
        tuple(
            CorpusSourcePolicy(
                source,
                source,
                "fixture",
                "sync",
                True,
                True,
                False,
            )
            for source in SOURCES
        )
    )
    workflow = SelectiveSenseExampleWorkflow(
        language,
        corpus,
        registry,
        NoTatoeba(),
        NoGeneration(),
        NoTatoeba(),
        difficulty=difficulty,

        beginner_forms=BeginnerFormPolicy(NoDictionaryEvidence()),
    )
    result = workflow.fetch_examples(preview, ("sense",))["sense"]
    by_text = {row.text.strip(): row for row in reversed(case.candidates)}
    return [
        Selection(
            by_text[row.text.strip()],
            (row.difficulty_note,) if row.difficulty_note else (),
            not bool(row.difficulty_note),
        )
        for row in result
    ], corpus.queries[0].max_results


def fast_warnings(row: Candidate) -> tuple[str, ...]:
    text = row.text.strip()
    warnings = []
    if not re.search(r"[。！？.!?][”’\"」』）)]*$", text):
        warnings.append("fragment or missing sentence ending")
    if METADATA.search(text):
        warnings.append("possible attribution, title or metadata")
    latin = len(LATIN.findall(text))
    if latin >= 12 and latin / max(1, len(text)) > 0.2:
        warnings.append("heavy foreign text or names")
    if not chinese_beginner_fit(text):
        warnings.append("may be harder than Beginner")
    if not row.translation.strip():
        warnings.append("translation unavailable; alignment unverified")
    return tuple(warnings)


def fast_rank(case: Case, rows: list[Candidate]) -> list[Selection]:
    readability = ChineseReadabilityRanker(
        FixtureFrequencies(case.frequency_counts)
    ).rank(
        [r.text for r in rows],
        target_forms=case.forms,
        deadline_monotonic=float("inf"),
    )
    tie = {item.original_index: index for index, item in enumerate(readability)}
    tagged = [(i, row, fast_warnings(row)) for i, row in enumerate(rows)]
    # Rules find warning signs, not semantic validity; gold annotations never enter here.
    tagged.sort(key=lambda item: (bool(item[2]), len(item[2]), tie[item[0]]))
    return [Selection(row, warnings, not warnings) for _, row, warnings in tagged]


def diverse_shortlist(ranked: list[Selection], limit: int = 12) -> list[Selection]:
    """Experimental source coverage: first two per source, then original rank.

    Does not use gold labels or promise sense coverage. It can displace good
    candidates in a strong source, so compare recall before considering wiring.
    """
    if not 1 <= limit <= 12:
        raise ValueError("Shortlist limit must be 1..12")
    counts: dict[str, int] = {}
    selected = []
    remaining = []
    for item in ranked:
        source = item.candidate.source
        if counts.get(source, 0) < 2:
            selected.append(item)
            counts[source] = counts.get(source, 0) + 1
        else:
            remaining.append(item)
    return (selected + remaining)[:limit]


def validate_corpus_preferences(value: object) -> dict[str, float]:
    """Explicit experimental weights, never inferred from broad index groups."""
    if not isinstance(value, dict) or any(
        not isinstance(key, str)
        or not key
        or key != key.casefold()
        or type(weight) not in (int, float)
        or not math.isfinite(weight)
        or not 0 <= weight <= 1
        for key, weight in value.items()
    ):
        raise ValueError(
            "Corpus preferences require lowercase corpus keys and finite weights in [0, 1]"
        )
    return {key: float(weight) for key, weight in value.items()}


def corpus_preference_rank(
    case: Case, preferences: dict[str, float]
) -> list[Selection]:
    """Offline corpus preference at retrieval and ordering; no fixed quotas.

    Indexed corpus refs use corpus_key:line_number. Unspecified corpora get zero
    boost, never exclusion. Rules still prefer candidates without known problems.
    Weights are caller hypotheses, not measured claims about corpus quality.
    """
    preferences = validate_corpus_preferences(preferences)
    rows = unique(source_order(case.candidates))

    def weight(row: Candidate) -> float:
        return preferences.get(row.ref.partition(":")[0].casefold(), 0.0)

    rows.sort(key=lambda row: -weight(row))
    ranked = fast_rank(case, rows[:30])
    ranked.sort(
        key=lambda item: (
            not item.preferred,
            -weight(item.candidate),
            len(item.warnings),
        )
    )
    return ranked[:12]


def review_batch(case: Case, ranked: list[Selection]) -> ReviewBatch:
    return ReviewBatch(
        case.term,
        case.sense,
        case.siblings,
        tuple(item.candidate.review_candidate() for item in ranked[:12]),
        case.release,
    )


def apply_review(ranked: list[Selection], outcome: ReviewOutcome) -> list[Selection]:
    """Fill twelve slots even if zero good examples exist; never rewrite data."""
    selected = []
    for item in ranked[:12]:
        warnings = list(item.warnings)
        verdict = outcome.verdicts.get(item.candidate.id)
        if outcome.status in {"reviewed", "cached"} and verdict is not None:
            warnings.extend(
                f"review {dimension}: {value}"
                for dimension, value in verdict.items()
                if value != "yes"
            )
        else:
            warnings.append(
                f"semantic review {outcome.status}; sense/alignment unverified"
            )
        selected.append(Selection(item.candidate, tuple(warnings), not warnings))
    return sorted(selected, key=lambda item: (not item.preferred, len(item.warnings)))


def metrics(rows: list[Selection], case: Case) -> dict:
    gold = case.gold
    top = rows[:3]
    assessed = [gold.get(item.candidate.id, {}) for item in top]
    good = sum(
        bool(v) and all(value == "yes" for value in v.values()) for v in assessed
    )
    eligible = {
        row.id
        for row in case.candidates
        if row.id in gold and all(v == "yes" for v in gold[row.id].values())
    }
    shortlist_good = sum(item.candidate.id in eligible for item in rows)
    return {
        "returned": len(rows),
        "fixture_good_available": len(eligible),
        "shortlist_gold_good": shortlist_good,
        "shortlist_good_recall": shortlist_good / len(eligible) if eligible else None,
        "top3_known_wrong_sense": sum(v.get("sense") == "no" for v in assessed),
        "top3_known_misaligned": sum(v.get("alignment") == "no" for v in assessed),
        "preferred_by_variant": sum(item.preferred for item in rows),
        "top3_gold_good": good,
        "top3_gold_assessed": sum(bool(v) for v in assessed),
        "top3_ids": [row.candidate.id for row in top],
        "sources": sorted({row.candidate.source for row in rows}),
        "rows": [asdict(item) for item in rows],
    }


def evaluate(case: Case) -> dict:
    beginner, beginner_limit = baseline(case, "beginner")
    advanced, advanced_limit = baseline(case, "advanced")
    balanced = balanced_pool(case)
    ordered = ChineseReadabilityRanker(FixtureFrequencies(case.frequency_counts)).rank(
        [row.text for row in balanced],
        target_forms=case.forms,
        deadline_monotonic=float("inf"),
    )
    retrieval_only = [
        Selection(balanced[r.original_index], (), r.beginner_fit) for r in ordered
    ][:12]
    rules_current = fast_rank(case, unique(source_order(case.candidates))[:30])[:12]
    all_rules = fast_rank(case, balanced)
    rules = all_rules[:12]
    diverse = diverse_shortlist(all_rules)
    from scripts.beginner_example_review import validate_review

    batch = review_batch(case, rules)
    unknown = dict.fromkeys(
        ("sense", "alignment", "complete", "natural", "beginner"), "unknown"
    )
    # Oracle diagnostic is an upper bound using fixture labels, NEVER model accuracy evidence.
    annotations = validate_review(
        batch, {row.id: case.gold.get(row.id, unknown) for row in batch.candidates}
    )
    oracle = apply_review(rules, ReviewOutcome("reviewed", annotations))
    diverse_batch = review_batch(case, diverse)
    diverse_annotations = validate_review(
        diverse_batch,
        {row.id: case.gold.get(row.id, unknown) for row in diverse_batch.candidates},
    )
    diverse_oracle = apply_review(
        diverse, ReviewOutcome("reviewed", diverse_annotations)
    )
    variants = {
        "current_advanced": advanced,
        "current_beginner": beginner,
        "balanced_readability": retrieval_only,
        "current_pool_fast_rules": rules_current,
        "balanced_fast_rules": rules,
        "diverse_shortlist_fast_rules": diverse,
        "diverse_shortlist_oracle_NOT_MODEL": diverse_oracle,
        "annotation_oracle_NOT_MODEL": oracle,
    }
    return {
        "case": case.id,
        "term": case.term,
        "selected_sense": case.sense,
        "siblings": case.siblings,
        "corpus_release": case.release,
        "frequency_status": "unavailable structural fallback"
        if case.frequency_counts is None
        else "fixture counts",
        "tatoeba_status": case.tatoeba_status,
        "baseline_query_limits": {
            "advanced": advanced_limit,
            "beginner": beginner_limit,
        },
        "review_request_key": batch.key,
        "variants": {key: metrics(value, case) for key, value in variants.items()},
    }


def upstream_retrieval_controls() -> list[dict]:
    """Probe the unchanged pre-readability scorer with constructed controls.

    This is upstream scoring only, not a real SQLite/POS-filter corpus replay.
    The primary fixture baselines replace the corpus port and bypass this gate.
    """
    from anki_builder_app.content.corpora.models import Example
    from anki_builder_app.content.corpora.scoring import score_example

    controls = (
        ("short-dialogue", "喝水", "我想喝水。", "I want to drink water.", "BWB"),
        (
            "dialogue-with-attribution",
            "喝水",
            "他说：“我想喝水。”",
            'He said, "I want to drink water."',
            "BWB",
        ),
        (
            "aligned-fiction",
            "净土",
            "这里是一片净土。",
            "This is an unspoiled place.",
            "BWB",
        ),
        (
            "misaligned-fiction",
            "净土",
            "这里是一片净土。",
            "Please close the window.",
            "BWB",
        ),
        (
            "same-text-formal-source",
            "净土",
            "这里是一片净土。",
            "This is an unspoiled place.",
            "UNPC",
        ),
    )
    results = []
    for label, term, zh, en, source in controls:
        scored = score_example(Example(zh, en, source), term)
        results.append(
            {
                "id": label,
                "provenance": "constructed diagnostic; not an observed corpus row",
                "term": term,
                "text": zh,
                "translation": en,
                "source": source,
                "beginner_structural_fit": chinese_beginner_fit(zh),
                "retrieval_eligible": scored is not None,
                "retrieval_score": scored.score if scored else None,
                "reasons": list(scored.reasons) if scored else [],
            }
        )
    return results


def report(
    path: Path = FIXTURE, *, corpus_preferences: dict[str, float] | None = None
) -> dict:
    root = Path(__file__).resolve().parents[1]
    source_paths = (
        "scripts/beginner_example_quality.py",
        "scripts/beginner_example_review.py",
        "scripts/benchmark_beginner_review.py",
        "anki_builder_app/content/examples/readability.py",
        "anki_builder_app/content/corpora/scoring.py",
        "anki_builder_app/content/corpora/index.py",
        "anki_builder_app/content/corpora/download.py",
        "anki_builder_app/deck_content/workflows/selective_add_examples.py",
    )
    result = {
        "source_sha256": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in source_paths
        },
        "schema": 1,
        "scope": "offline nonproduction pilot",
        "fixture_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "real_model_performance": "unmeasured; no isolated endpoint configured or contacted",
        "integration_recommendation": "not qualified: model quality and five-user eight-second completion unmeasured",
        "limitations": [
            "Observed excerpts are partial; missing translations/frequencies were not reconstructed as evidence.",
            "Synthetic controls and oracle annotations are not independent model evaluation.",
            "Source balancing replays a captured pool, not live retrieval latency/recall.",
            "Baseline fixture corpus ports bypass upstream retrieval/POS filtering; separate constructed controls expose scorer behavior.",
        ],
        "upstream_retrieval_controls": upstream_retrieval_controls(),
        "cases": [evaluate(case) for case in load_cases(path)],
    }
    if corpus_preferences is not None:
        weights = validate_corpus_preferences(corpus_preferences)
        result["experimental_corpus_preferences"] = weights
        for case, case_report in zip(load_cases(path), result["cases"], strict=True):
            case_report["variants"]["corpus_preference_EXPERIMENT"] = metrics(
                corpus_preference_rank(case, weights), case
            )
    return result


class RecordedReviewer:
    """Replay separately obtained responses bound to the entire prompt fingerprint."""

    def __init__(self, responses: dict):
        self.responses = responses

    async def review(self, batch: ReviewBatch) -> object:
        if batch.key not in self.responses:
            raise LookupError("No recorded response for this exact batch")
        return self.responses[batch.key]


async def evaluate_recorded(cases: tuple[Case, ...], responses: dict) -> list[dict]:
    scheduler = ReviewScheduler(RecordedReviewer(responses))
    results = []
    try:
        for case in cases:
            ranked = fast_rank(case, balanced_pool(case))
            outcome = await scheduler.review(case.id, review_batch(case, ranked))
            results.append(
                {
                    "case": case.id,
                    "review_status": outcome.status,
                    "metrics": metrics(apply_review(ranked, outcome), case),
                }
            )
    finally:
        await scheduler.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=FIXTURE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Omit repeated candidate rows from the report",
    )
    parser.add_argument(
        "--review-results",
        type=Path,
        help="Optional local JSON mapping exact batch keys to recorded verdict objects",
    )
    parser.add_argument(
        "--requests",
        type=Path,
        help="Write review prompts for a future isolated experiment; never sends them",
    )
    parser.add_argument(
        "--corpus-preferences",
        type=Path,
        help="Optional offline corpus-key weight JSON; never changes application configuration",
    )
    args = parser.parse_args()
    cases = load_cases(args.fixtures)
    preferences = (
        None
        if args.corpus_preferences is None
        else validate_corpus_preferences(
            json.loads(args.corpus_preferences.read_text(encoding="utf-8"))
        )
    )
    result = report(args.fixtures, corpus_preferences=preferences)
    if args.review_results:
        result["recorded_reviews_UNVERIFIED_ORIGIN"] = asyncio.run(
            evaluate_recorded(
                cases,
                json.loads(args.review_results.read_text(encoding="utf-8")),
            )
        )
        result["recorded_review_sha256"] = hashlib.sha256(
            args.review_results.read_bytes()
        ).hexdigest()
    if args.requests:
        requests = []
        for case in cases:
            batch = review_batch(case, fast_rank(case, balanced_pool(case)))
            requests.append(
                {"case": case.id, "key": batch.key, "prompt": batch.prompt()}
            )
        args.requests.write_text(
            json.dumps(requests, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.compact:
        for case_report in result["cases"]:
            for variant in case_report["variants"].values():
                variant.pop("rows", None)
        for recorded in result.get("recorded_reviews_UNVERIFIED_ORIGIN", []):
            recorded["metrics"].pop("rows", None)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
