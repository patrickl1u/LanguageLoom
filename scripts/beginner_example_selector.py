"""Local, network-free corpus capture, SQLite replay and Beginner calibration.

Capture never loads a model. Recorded HanLP tags and independent judgments are
separate inputs; absent evidence stays unknown and cannot pass acceptance.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
from itertools import product
import json
from pathlib import Path
from statistics import median
import sqlite3
from tempfile import TemporaryDirectory
import time

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleQuery,
)
from anki_builder_app.content.corpora.hanlp_filter import sentence_has_valid_term
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
    iter_query_candidates,
    create_fts_table,
    create_short_cjk_terms_table,
    insert_fts_rows,
    insert_short_cjk_term_rows,
)
from anki_builder_app.content.corpora.indexed_examples import (
    DefaultIndexedCorpusExampleProvider,
    IndexedCorpusSource,
)
from anki_builder_app.content.corpora.sqlite import connect_immutable
from anki_builder_app.content.examples.beginner import (
    BeginnerExamplePolicy,
    ChineseBeginnerExampleRanker,
    INITIAL_BEGINNER_POLICY,
)
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.deck_content.positioning import (
    FrequencyLookupResult,
    WordFrequencyRepository,
)
from anki_builder_app.languages.chinese.script import to_simplified
from scripts.corpus_release import verify_release

SOURCES = ("general", "literary", "zhwiki", "mnbvc", "wmt")
DIMENSIONS = ("complete", "standalone", "natural", "sense", "alignment", "beginner")
ROOT = Path(__file__).resolve().parents[1]
SELECTION_SOURCE_FILES = (
    "scripts/beginner_example_selector.py",
    "anki_builder_app/content/corpora/example_retrieval.py",
    "anki_builder_app/content/corpora/hanlp_filter.py",
    "anki_builder_app/content/corpora/index.py",
    "anki_builder_app/content/corpora/indexed_examples.py",
    "anki_builder_app/content/corpora/scoring.py",
    "anki_builder_app/content/examples/beginner.py",
    "anki_builder_app/content/examples/beginner_occurrences.py",
    "anki_builder_app/deck_content/workflows/selective_add_examples.py",
)


def selection_source_hashes() -> dict[str, str]:
    return {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in SELECTION_SOURCE_FILES
    }


def require_capture_source_compatibility(document: dict) -> None:
    """Reject a source-bound capture if replay code changed after collection."""

    recorded = document.get("source_sha256")
    if recorded is not None and recorded != selection_source_hashes():
        raise ValueError("captured selector source does not match current source")


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def row_id(row: dict) -> str:
    return digest(
        {key: row[key] for key in ("source_id", "corpus_key", "line_no", "zh", "en")}
    )


class CapturedFrequencies:
    def __init__(self, counts: dict[str, int] | None):
        self.counts = counts
        self.uncaptured_terms = False

    def frequencies(self, terms, *, deadline_monotonic):
        requested = set(terms)
        if self.counts is not None and not requested.issubset(self.counts):
            self.uncaptured_terms = True
            return FrequencyLookupResult({}, "uncaptured frequency terms")
        return FrequencyLookupResult(
            self.counts or {}, "not captured" if self.counts is None else ""
        )


class RecordingFrequencies:
    def __init__(self, repository: WordFrequencyRepository):
        self.repository = repository
        self.result = FrequencyLookupResult({})

    def frequencies(self, terms, *, deadline_monotonic):
        result = self.repository.frequencies(
            terms, deadline_monotonic=deadline_monotonic
        )
        self.result = FrequencyLookupResult(
            self.result.counts | {term: result.counts.get(term, 0) for term in terms},
            self.result.unavailable_reason or result.unavailable_reason,
        )
        return result


def capture_frequencies(case: dict, repository: WordFrequencyRepository) -> dict:
    """Record both tokenizers so the old baseline never invents missing counts."""
    from types import SimpleNamespace

    recorder = RecordingFrequencies(repository)
    candidates = [
        SimpleNamespace(
            text=row["zh"],
            translation=row["en"],
            ref=f"{row['corpus_key']}:{row['line_no']}",
        )
        for row in case["rows"]
    ]
    candidates.extend(CorpusExampleCandidate(**item) for item in case.get("tatoeba", [])[:1])
    ChineseBeginnerExampleRanker(recorder, to_simplified, INITIAL_BEGINNER_POLICY).rank(
        candidates, target_forms=case["forms"], deadline_monotonic=float("inf")
    )
    ChineseReadabilityRanker(recorder).rank(
        [candidate.text for candidate in candidates],
        target_forms=case["forms"],
        deadline_monotonic=float("inf"),
    )
    return {
        "frequency_counts": None
        if recorder.result.unavailable_reason
        else recorder.result.counts,
        "frequency_unavailable_reason": recorder.result.unavailable_reason,
        "frequency_tokenizers": ["old_beginner", "chinese_beginner_v1"],
    }


def capture(
    release_dir: Path,
    queries: list[dict],
    *,
    candidate_limit: int = 500,
    local_snapshot: bool = False,
    source_timeout_seconds: float = 10.0,
    keyed_timeout_seconds: float | None = None,
) -> dict:
    """Read immutable indexes; preserve the union of old and new raw SQL pools."""
    if not 1 <= candidate_limit <= 100_000:
        raise ValueError("candidate limit must be 1..100000")
    if not 0 < source_timeout_seconds <= 600:
        raise ValueError("source timeout must be greater than zero and at most 600 seconds")
    if keyed_timeout_seconds is not None and not 0 < keyed_timeout_seconds <= 600:
        raise ValueError("keyed timeout must be greater than zero and at most 600 seconds")
    keyed_timeout = keyed_timeout_seconds or source_timeout_seconds
    manifest_path = release_dir / "corpus-release.json"
    if local_snapshot:
        paths = [release_dir / f"{source}_index.sqlite3" for source in SOURCES]
        paths.append(release_dir / "word_frequency.sqlite3")
        if any(
            Path(str(path) + suffix).exists()
            for path in paths
            for suffix in ("-wal", "-journal")
        ):
            raise ValueError(
                "local snapshot has an active journal; use an immutable copy"
            )
        identity = ""  # A stat-bound local snapshot is not a protected release ID.
    else:
        manifest = verify_release(release_dir, manifest_path)
        identity = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        paths = [release_dir / entry["name"] for entry in manifest["files"]] + [
            manifest_path
        ]
    before = {path: (path.stat().st_size, path.stat().st_mtime_ns) for path in paths}
    cases = []
    for query in queries:
        if query["split"] not in {"development", "heldout"} or not query["forms"]:
            raise ValueError("queries require a frozen split and target forms")
        tatoeba_status = query.get("tatoeba_status", "not_captured")
        tatoeba = query.get("tatoeba", [])
        if (
            tatoeba_status not in {"hit", "miss", "unavailable", "not_captured"}
            or not isinstance(tatoeba, list)
            or len(tatoeba) != int(tatoeba_status == "hit")
        ):
            raise ValueError("Tatoeba observation status and payload disagree")
        if tatoeba:
            observed = CorpusExampleCandidate(**tatoeba[0])
            if observed.source_id != "tatoeba" or not observed.text.strip():
                raise ValueError("recorded Tatoeba candidate is invalid")
        rows = {}
        inventory = {}
        statuses = {}
        phase_statuses: dict[str, dict[str, str]] = {}
        query_reports: dict[str, list[dict]] = {}
        started = time.monotonic()
        for source in SOURCES:
            path = release_dir / f"{source}_index.sqlite3"
            settings = CorpusSearchSettings(candidate_limit, 10, 1, False)
            keys = IndexedCorpusSearcher(path, settings).corpus_keys()
            inventory[source] = keys
            phase_statuses[source] = {}
            query_reports[source] = []
            # Keep the old baseline and new keyed pool independently bounded.
            # An old unpartitioned LIKE timeout must not hide the Beginner pool.
            for phase, groups in (
                ("baseline_unpartitioned", [None]),
                ("beginner_keyed", [[key] for key in keys]),
            ):
                connection = connect_immutable(path)
                connection.row_factory = sqlite3.Row
                phase_timeout = source_timeout_seconds if phase == "baseline_unpartitioned" else keyed_timeout
                deadline = time.monotonic() + phase_timeout
                connection.set_progress_handler(
                    lambda deadline=deadline: int(time.monotonic() >= deadline), 1000
                )
                phase_status = "complete"
                try:
                    for group in groups:
                        limit = (
                            candidate_limit
                            if group is None
                            else max(
                                1,
                                candidate_limit // max(1, len(keys) * len(query["forms"])),
                            )
                        )
                        for form in query["forms"]:
                            query_started = time.monotonic()
                            yielded = 0
                            status = "complete"
                            try:
                                for raw in iter_query_candidates(
                                    connection,
                                    form,
                                    group,
                                    limit,
                                    narrow_corpus_range=group is not None,
                                ):
                                    row = dict(raw) | {"source_id": source}
                                    rows[row_id(row)] = row
                                    yielded += 1
                            except sqlite3.OperationalError as exc:
                                if "interrupted" not in str(exc).lower():
                                    raise
                                status = "timeout_partial"
                                phase_status = status
                            query_reports[source].append({
                                "phase": phase,
                                "corpus_key": group[0] if group else None,
                                "form": form,
                                "limit": limit,
                                "rows_yielded": yielded,
                                "status": status,
                                "elapsed_seconds": time.monotonic() - query_started,
                            })
                            if status != "complete":
                                break
                        if phase_status != "complete":
                            break
                finally:
                    connection.close()
                phase_statuses[source][phase] = phase_status
            statuses[source] = (
                "complete"
                if all(status == "complete" for status in phase_statuses[source].values())
                else "timeout_partial"
            )
        case = dict(query) | {
            "rows": list(rows.values()),
            "inventory": inventory,
            "capture_source_status": statuses,
            "capture_phase_status": phase_statuses,
            "capture_query_reports": query_reports,
            "pos_tags": {},
            "tatoeba_status": tatoeba_status,
            "tatoeba": tatoeba,
            "frequency_counts": None,
            "release_id": identity,
            "candidate_limit": candidate_limit,
            "capture_seconds": time.monotonic() - started,
        }
        case.update(
            capture_frequencies(
                case, WordFrequencyRepository(release_dir / "word_frequency.sqlite3")
            )
        )
        cases.append(case)
        print(
            f"Captured {case['id']}: {len(rows)} rows, source status {statuses}",
            flush=True,
        )
    if any(
        (path.stat().st_size, path.stat().st_mtime_ns) != value
        for path, value in before.items()
    ):
        raise ValueError("corpus release changed during capture")
    return {
        "schema": 1,
        "provenance": "local_index_snapshot"
        if local_snapshot
        else "immutable_release_capture",
        "release_id": identity,
        "source_file_observations": {
            path.name: {"bytes": stat[0], "mtime_ns": stat[1]}
            for path, stat in before.items()
        },
        "query_sha256": digest(queries),
        "source_sha256": selection_source_hashes(),
        "source_timeout_seconds": source_timeout_seconds,
        "keyed_timeout_seconds": keyed_timeout,
        "cases": cases,
        "limitations": [
            "Bounded captured pool; not exhaustive corpus recall.",
            "POS recordings, Tatoeba observations and independent labels remain separate inputs.",
            "Book/chapter provenance is unavailable in the flat release indexes.",
        ],
    }


def _recorded_inventory_searcher(searcher_cls, keys):
    """Restore captured index membership, including corpora with zero hits.

    Candidate searches still execute real SQLite queries. Deriving membership
    only from captured matching rows would alter the production scan allocation.
    """
    inventory = tuple(keys)

    class RecordedInventorySearcher(searcher_cls):
        def corpus_keys(self):
            return list(inventory)

    return RecordedInventorySearcher


def replay(case: dict, policy: BeginnerExamplePolicy) -> dict:
    """Run real SQL, real term/POS validation and the application rankers offline."""
    with TemporaryDirectory(prefix="beginner-selector-") as directory:
        sources = []
        for source in SOURCES:
            rows = [row for row in case["rows"] if row["source_id"] == source]
            inventory = case.get("inventory", {})
            if not rows and source not in inventory:
                continue
            path = Path(directory) / f"{source}.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "CREATE TABLE examples (id INTEGER PRIMARY KEY, corpus_key TEXT, corpus_name TEXT, line_no INTEGER, zh TEXT, en TEXT)"
                )
                connection.execute(
                    "CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)"
                )
                connection.executemany(
                    "INSERT INTO examples VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            r["id"],
                            r["corpus_key"],
                            r["corpus_name"],
                            r["line_no"],
                            r["zh"],
                            r["en"],
                        )
                        for r in rows
                    ],
                )
                connection.execute(
                    "CREATE INDEX idx_examples_corpus ON examples(corpus_key)"
                )
                text_rows = [(r["id"], r["zh"]) for r in rows]
                create_short_cjk_terms_table(connection)
                insert_short_cjk_term_rows(connection, text_rows)
                fts_available = create_fts_table(connection)
                if fts_available:
                    insert_fts_rows(connection, text_rows)
                connection.executemany(
                    "INSERT INTO metadata VALUES (?, ?)",
                    [
                        ("short_cjk_terms", "1"),
                        ("fts_trigram", "1" if fts_available else "0"),
                    ],
                )
            cls = (
                IndexedCorpusSearcher
                if source in {"general", "literary"}
                else ChineseOnlyIndexedCorpusSearcher
            )
            if source in inventory:
                cls = _recorded_inventory_searcher(cls, inventory[source])
            sources.append(IndexedCorpusSource(source, path, cls))
        missing_tags: set[str] = set()

        def tagger(text):
            tags = case.get("pos_tags", {}).get(text)
            if not tags:
                missing_tags.add(text)
                return []
            return [tuple(pair) for pair in tags]

        def validate(text, term, *, card_pos=None):
            return sentence_has_valid_term(text, term, card_pos=card_pos, tagger=tagger)

        provider = DefaultIndexedCorpusExampleProvider(
            tuple(sources),
            CorpusSearchSettings(case["candidate_limit"], 0, 1, False),
            candidate_limit=case["candidate_limit"],
            beginner_policy=policy,
            validate_term=validate,
        )
        frequencies = CapturedFrequencies(case.get("frequency_counts"))
        ids = {
            (r["source_id"], f"{r['corpus_key']}:{r['line_no']}"): row_id(r)
            for r in case["rows"]
        }
        # Historical capture schema records one Tatoeba result. This replay
        # cannot qualify the newer Beginner candidate-window provider.
        tatoeba = [CorpusExampleCandidate(**x) for x in case.get("tatoeba", [])[:1]]
        for item in tatoeba:
            ids[(item.source_id, item.ref)] = digest(asdict(item))
        output = {}
        for mode, limit in (
            ("advanced", 12),
            ("old_beginner", 30),
            ("sentence_rules", 100),
            ("corpus_only", 100),
            ("beginner", 100),
        ):
            start = time.perf_counter()
            beginner_mode = mode not in {"advanced", "old_beginner"}
            variant_policy = (
                replace(policy, corpus_weight=0) if mode == "sentence_rules" else policy
            )
            result = replace(provider, beginner_policy=variant_policy).lookup(
                CorpusExampleQuery(
                    tuple(case["forms"]),
                    case["pos"],
                    max_results=limit,
                    selection_policy="chinese_beginner_v1"
                    if beginner_mode
                    else "standard",
                )
            )
            unique = {}
            for item in [*result.candidates, *tatoeba]:
                key = to_simplified(item.text.strip()) if beginner_mode else item.text
                existing = unique.get(key)
                if existing is None or (
                    beginner_mode
                    and not existing.translation.strip()
                    and item.translation.strip()
                ):
                    unique[key] = item
            pool = list(unique.values())
            assessments = []
            if mode == "old_beginner":
                ordered = ChineseReadabilityRanker(frequencies).rank(
                    [x.text for x in pool],
                    target_forms=case["forms"],
                    deadline_monotonic=float("inf"),
                )
                ranked = [pool[x.original_index] for x in ordered]
            elif mode in {"beginner", "sentence_rules"}:
                ordered = ChineseBeginnerExampleRanker(
                    frequencies, to_simplified, variant_policy
                ).rank(
                    pool, target_forms=case["forms"], deadline_monotonic=float("inf")
                )
                ranked = [pool[x.original_index] for x in ordered]
                assessments = [asdict(x) for x in ordered]
            elif mode == "corpus_only":
                # Diagnostic ablation on the expanded pool; not a shipping policy.
                ranked = sorted(pool, key=lambda x: -policy.prior(x.ref))
            else:
                ranked = pool
            if beginner_mode and len(ranked) > 12 and not any(
                item.translation.strip() for item in ranked[:12]
            ):
                for index in range(12, len(ranked)):
                    if ranked[index].translation.strip():
                        ranked.insert(11, ranked.pop(index))
                        break
            output[mode] = {
                "retrieved_ids": [ids[(x.source_id, x.ref)] for x in pool],
                "retrieved_with_translation_count": sum(
                    bool(x.translation.strip()) for x in pool
                ),
                "selected_ids": [ids[(x.source_id, x.ref)] for x in ranked[:12]],
                "selected_with_translation_count": sum(
                    bool(x.translation.strip()) for x in ranked[:12]
                ),
                "assessments": assessments,
                "elapsed_seconds": time.perf_counter() - start,
                "source_reports": [asdict(x) for x in result.source_reports],
            }
        output["pos_verified"] = not missing_tags
        output["frequency_verified"] = (
            case.get("frequency_counts") is not None
            and not frequencies.uncaptured_terms
        )
        return output


def usable(label: dict) -> bool | None:
    return _usable_dimensions(label, DIMENSIONS)


def _usable_dimensions(label: dict, dimensions: tuple[str, ...]) -> bool | None:
    values = [label.get(name, "unknown") for name in dimensions]
    if any(x not in {"yes", "no", "unknown"} for x in values):
        raise ValueError("judgments must be yes, no or unknown")
    if "no" in values:
        return False
    return True if all(x == "yes" for x in values) else None


def metrics(selection: dict, labels: dict) -> dict:
    ids = selection["selected_ids"]
    top = ids[:3]
    known = [usable(labels.get(key, {})) for key in top]
    chinese_dimensions = tuple(d for d in DIMENSIONS if d != "alignment")
    chinese_known = [
        _usable_dimensions(labels.get(key, {}), chinese_dimensions) for key in top
    ]
    fully_judged = all(
        all(labels.get(key, {}).get(d) in {"yes", "no"} for d in DIMENSIONS)
        for key in top
    )
    chinese_fully_judged = all(
        all(labels.get(key, {}).get(d) in {"yes", "no"} for d in chinese_dimensions)
        for key in top
    )
    good = {key for key, label in labels.items() if usable(label) is True}
    return {
        "count": len(ids),
        "retrieved_with_translation_count": selection.get(
            "retrieved_with_translation_count"
        ),
        "selected_with_translation_count": selection.get(
            "selected_with_translation_count"
        ),
        "assessed_top3": sum(x is not None for x in known),
        "usable_at3": sum(x is True for x in known) / len(top)
        if top and fully_judged
        else None,
        "chinese_usable_at3": sum(x is True for x in chinese_known) / len(top)
        if top and chinese_fully_judged
        else None,
        "alignment_unknown_at3": sum(
            labels.get(key, {}).get("alignment", "unknown") == "unknown"
            for key in top
        ),
        "meaning_alignment_errors_at3": sum(
            any(labels.get(key, {}).get(d) == "no" for d in ("sense", "alignment"))
            for key in top
        ),
        "meaning_alignment_unknown_at3": sum(
            not any(labels.get(key, {}).get(d) == "no" for d in ("sense", "alignment"))
            and not all(
                labels.get(key, {}).get(d) == "yes" for d in ("sense", "alignment")
            )
            for key in top
        ),
        "known_good_retrieval_recall": len(
            good.intersection(selection["retrieved_ids"])
        )
        / len(good)
        if good
        else None,
        "known_good_top12_recall": len(good.intersection(ids)) / len(good)
        if good
        else None,
        "elapsed_seconds": selection["elapsed_seconds"],
    }


def check_splits(cases: list[dict]) -> None:
    seen: dict[str, str] = {}
    ids = set()
    for case in cases:
        if case["id"] in ids or case["split"] not in {"development", "heldout"}:
            raise ValueError(
                "unique case IDs and explicit development/heldout splits are required"
            )
        ids.add(case["id"])
        keys = [f"term:{to_simplified(x)}" for x in case["forms"]]
        for row in case["rows"]:
            keys.append(f"sentence:{to_simplified(row['zh']).strip()}")
            if row.get("book_id"):
                keys.append(f"book:{row['corpus_key']}:{row['book_id']}")
        for key in keys:
            if key in seen and seen[key] != case["split"]:
                raise ValueError("term, sentence or book leaks across benchmark splits")
            seen[key] = case["split"]


def evaluate(
    capture_document: dict, judgments: dict, policy: BeginnerExamplePolicy
) -> dict:
    cases = capture_document["cases"]
    check_splits(cases)
    current_source_hashes = selection_source_hashes()
    source_compatible = capture_document.get("source_sha256") == current_source_hashes
    results = []
    for case in cases:
        replayed = replay(case, policy)
        labels = judgments.get("cases", {}).get(case["id"], {})
        results.append(
            {
                "id": case["id"],
                "split": case["split"],
                "pos_verified": replayed["pos_verified"],
                "frequency_verified": replayed["frequency_verified"],
                "variants": {
                    mode: metrics(replayed[mode], labels)
                    for mode in (
                        "advanced",
                        "old_beginner",
                        "sentence_rules",
                        "corpus_only",
                        "beginner",
                    )
                },
                "selection": replayed,
            }
        )
    heldout = [x for x in results if x["split"] == "heldout"]
    complete = bool(heldout) and all(
        x["variants"][mode]["usable_at3"] is not None
        for x in heldout
        for mode in ("old_beginner", "beginner")
    )
    improved: bool | None = None
    no_regression: bool | None = None
    if complete:
        improved = sum(
            x["variants"]["beginner"]["usable_at3"] for x in heldout
        ) > sum(x["variants"]["old_beginner"]["usable_at3"] for x in heldout)
    definite_regression = any(
        x["variants"]["beginner"]["count"]
        < x["variants"]["old_beginner"]["count"]
        or x["variants"]["beginner"]["meaning_alignment_errors_at3"]
        > x["variants"]["old_beginner"]["meaning_alignment_errors_at3"]
        + x["variants"]["old_beginner"]["meaning_alignment_unknown_at3"]
        for x in heldout
    )
    if definite_regression:
        no_regression = False
    elif complete:
        no_regression = True
    evidence_complete = (
        capture_document.get("provenance") == "immutable_release_capture"
        and source_compatible
        and judgments.get("capture_sha256") == digest(capture_document)
        and judgments.get("review_status") == "independently_reviewed"
        and all(x["pos_verified"] for x in results)
        and all(x["frequency_verified"] for x in results)
        and all(
            x.get("frequency_counts") is not None
            and x.get("frequency_tokenizers") == ["old_beginner", "chinese_beginner_v1"]
            and x.get("capture_source_status")
            == {source: "complete" for source in SOURCES}
            and x.get("tatoeba_status") in {"hit", "miss", "unavailable"}
            for x in cases
        )
    )
    return {
        "schema": 1,
        "capture_sha256": digest(capture_document),
        "policy": asdict(policy),
        "quality_gate_passed": bool(improved and no_regression and evidence_complete),
        "heldout_fully_judged": complete,
        "heldout_improved": improved,
        "coverage_and_meaning_nonregression": no_regression,
        "evidence_complete": evidence_complete,
        "source_compatible": source_compatible,
        "timing_scope": "local bounded SQLite replay; not live chooser or service concurrency latency",
        "release_ready": False,
        "cases": results,
        "source_sha256": current_source_hashes,
    }


def calibrate(document: dict, judgments: dict) -> BeginnerExamplePolicy:
    """Development-only grid, smoothed source priors and deterministic tie breaks."""
    require_capture_source_compatibility(document)
    check_splits(document["cases"])
    if judgments.get("capture_sha256") != digest(document):
        raise ValueError("judgments must bind the exact capture")
    development = [x for x in document["cases"] if x["split"] == "development"]
    if any(
        case["id"] not in judgments.get("prior_sample_ids", {}) for case in development
    ):
        raise ValueError(
            "explicit source sample IDs are required for corpus calibration"
        )
    calibration_identity = digest(
        {
            "development": development,
            "prior_sample_ids": {
                case["id"]: sorted(judgments["prior_sample_ids"][case["id"]])
                for case in development
            },
            "judgments": {
                case["id"]: {
                    key: {
                        dimension: label.get(dimension, "unknown")
                        for dimension in DIMENSIONS
                    }
                    for key, label in judgments.get("cases", {})
                    .get(case["id"], {})
                    .items()
                }
                for case in development
            },
        }
    )
    counts: dict[str, dict[str, list[int]]] = {}
    for case in development:
        labels = judgments.get("cases", {}).get(case["id"], {})
        sample_ids = set(judgments["prior_sample_ids"][case["id"]])
        if not sample_ids.issubset({row_id(row) for row in case["rows"]}):
            raise ValueError("source sample IDs must belong to the captured case")
        for row in case["rows"]:
            if row_id(row) not in sample_ids:
                continue
            good = usable(labels.get(row_id(row), {}))
            if good is not None:
                term = to_simplified(case["forms"][0])
                total = counts.setdefault(row["corpus_key"].casefold(), {}).setdefault(
                    term, [0, 0]
                )
                total[0] += int(good)
                total[1] += 1
    if not any(
        usable(label) is not None
        for case in development
        for label in judgments.get("cases", {}).get(case["id"], {}).values()
    ):
        raise ValueError("development judgments are required; unknown is not negative")
    # Equal term weight prevents a large common-word pool dominating a corpus
    # estimate. Center eligible estimates on their median: sparse/unseen sources
    # must be neutral relative to measured sources, not gain a bonus merely
    # because their smoothed usable rate was never measured.
    measured = {
        key: (sum(g / n for g, n in terms.values()) + 2) / (len(terms) + 4)
        for key, terms in counts.items()
        if len(terms) >= 3 and sum(n for _, n in terms.values()) >= 10
    }
    center = median(measured.values()) if measured else 0.5
    priors = tuple(
        sorted(
            (key, min(1.0, max(0.0, 0.5 + measured[key] - center)) if key in measured else 0.5)
            for key in counts
        )
    )
    best = None
    best_key = None
    for weight in (0.0, 0.05, 0.1):
        for coefficients in product((1.0, 2.0, 4.0), repeat=3):
            policy = replace(
                INITIAL_BEGINNER_POLICY,
                version="chinese-beginner-v1-calibration-" + calibration_identity,
                corpus_weight=weight,
                corpus_priors=priors,
                sentence_weights=coefficients,
            )
            values = []
            errors = 0
            for case in development:
                result = metrics(
                    replay(case, policy)["beginner"],
                    judgments["cases"].get(case["id"], {}),
                )
                if result["usable_at3"] is None:
                    raise ValueError(
                        "all development top-three candidates need judgments before calibration"
                    )
                values.append(result["usable_at3"])
                errors += result["meaning_alignment_errors_at3"]
            key = (
                sum(values) / len(values),
                -errors,
                -weight,
                tuple(-x for x in coefficients),
            )
            if best_key is None or key > best_key:
                best_key, best = key, policy
    if best is None:
        raise ValueError("development cases are required")
    return best


def read_policy(path: Path | None) -> BeginnerExamplePolicy:
    if path is None:
        return INITIAL_BEGINNER_POLICY
    value = json.loads(path.read_text())
    value["sentence_weights"] = tuple(value["sentence_weights"])
    value["corpus_priors"] = tuple(tuple(x) for x in value["corpus_priors"])
    return BeginnerExamplePolicy(**value)


def review_sheet(
    document: dict,
    *,
    split: str = "development",
    policy: BeginnerExamplePolicy | None = None,
) -> dict:
    """Blind a manageable union of selector outputs and a stable source sample.

    Default to development so a first review cannot expose held-out choices.
    This is a diagnostic sample, not an unbiased corpus-quality estimate.
    """
    require_capture_source_compatibility(document)
    if split not in {"development", "heldout"}:
        raise ValueError("review split must be development or heldout")
    if split == "heldout":
        if policy is None:
            raise ValueError("heldout review requires an explicit frozen policy")
        check_splits(document["cases"])
    selected_policy = policy or INITIAL_BEGINNER_POLICY
    cases = [case for case in document["cases"] if case["split"] == split]
    check_splits(cases)
    selected = {}
    prior_samples = {}
    for case in cases:
        replayed = replay(case, selected_policy)
        ids = set()
        for mode in (
            "advanced",
            "old_beginner",
            "sentence_rules",
            "corpus_only",
            "beginner",
        ):
            ids.update(replayed[mode]["selected_ids"])
        rows = sorted(case["rows"], key=row_id)
        sample_ids = set()
        for corpus in sorted({row["corpus_key"] for row in rows}):
            sample_ids.update(
                row_id(row)
                for row in [r for r in rows if r["corpus_key"] == corpus][:5]
            )
        prior_samples[case["id"]] = sorted(sample_ids)
        ids.update(sample_ids)
        selected[case["id"]] = {
            row_id(row): {
                "text": row["zh"],
                "translation": row["en"],
                **{name: "unknown" for name in DIMENSIONS},
            }
            for row in rows
            if row_id(row) in ids
        }
        for item in case.get("tatoeba", [])[:1]:
            key = digest(asdict(CorpusExampleCandidate(**item)))
            if key in ids:
                selected[case["id"]][key] = {
                    "text": item["text"],
                    "translation": item["translation"],
                    **{name: "unknown" for name in DIMENSIONS},
                }
    return {
        "capture_sha256": digest(document),
        "review_status": "unreviewed",
        "split": split,
        "policy": asdict(selected_policy),
        "prior_sample_ids": prior_samples,
        "sampling": "union of five top-twelve outputs and five hash-ordered rows per corpus; diagnostic, not population prevalence",
        "contexts": {
            case["id"]: {key: case.get(key) for key in ("forms", "sense", "siblings")}
            for case in cases
        },
        "cases": selected,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    capture_parser = sub.add_parser("capture")
    location = capture_parser.add_mutually_exclusive_group(required=True)
    location.add_argument("--release-dir", type=Path)
    location.add_argument("--local-indexes-dir", type=Path)
    capture_parser.add_argument("--queries", type=Path, required=True)
    capture_parser.add_argument("--candidate-limit", type=int, default=500)
    capture_parser.add_argument("--source-timeout-seconds", type=float, default=10.0)
    capture_parser.add_argument("--keyed-timeout-seconds", type=float)
    for command in ("evaluate", "calibrate", "review-sheet"):
        child = sub.add_parser(command)
        child.add_argument("--capture", type=Path, required=True)
        if command != "review-sheet":
            child.add_argument("--judgments", type=Path, required=True)
        if command in {"evaluate", "review-sheet"}:
            child.add_argument("--policy", type=Path)
        if command == "review-sheet":
            child.add_argument(
                "--split", choices=("development", "heldout"), default="development"
            )
        child.add_argument("--output", type=Path, required=True)
    capture_parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "capture":
        result = capture(
            args.release_dir or args.local_indexes_dir,
            json.loads(args.queries.read_text()),
            candidate_limit=args.candidate_limit,
            local_snapshot=args.local_indexes_dir is not None,
            source_timeout_seconds=args.source_timeout_seconds,
            keyed_timeout_seconds=args.keyed_timeout_seconds,
        )
    else:
        document = json.loads(args.capture.read_text())
        if args.command == "review-sheet":
            result = review_sheet(
                document,
                split=args.split,
                policy=read_policy(args.policy) if args.policy is not None else None,
            )
        else:
            judgments = json.loads(args.judgments.read_text())
            result = (
                asdict(calibrate(document, judgments))
                if args.command == "calibrate"
                else evaluate(document, judgments, read_policy(args.policy))
            )
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
