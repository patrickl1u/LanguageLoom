"""Dry-run sense-split preview for indexed Mandarin vocab cards.

This script writes JSON/text audit files only. It does not write to Anki.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import time
from pathlib import Path
from typing import Any

import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.deck_content.sense_split import (
    SenseDecision,
    SenseExampleCandidate,
    build_sense_card_candidates,
    choose_examples_for_senses,
    evaluate_sense_decisions,
    split_definition_senses,
)
from anki_builder_app.content.corpora.hanlp_filter import get_hanlp, sentence_has_valid_term
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
)
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.examples.factory import create_configured_tatoeba_source
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.languages.chinese.script import lookup_variants


SCHEMA_VERSION = "v6-chinese-quality-corpus-pools"
DEFAULT_INPUT_PREVIEW = WORKSPACE_ROOT / "runtime" / "sense_split_studied_candidates_v5_319.json"
DEFAULT_OUTPUT_JSON = WORKSPACE_ROOT / "runtime" / "sense_split_studied_candidates_v6_319.json"
DEFAULT_OUTPUT_TEXT = WORKSPACE_ROOT / "runtime" / "sense_split_studied_candidates_v6_319.txt"
DATA_DIR = Path(os.getenv("ANKI_BUILDER_DATA_DIR", WORKSPACE_ROOT / "data"))
GENERAL_CORPUS_INDEX = Path(os.getenv("GENERAL_CORPUS_INDEX", DATA_DIR / "corpora" / "general_index.sqlite3"))
LITERARY_CORPUS_INDEX = Path(os.getenv("LITERARY_CORPUS_INDEX", DATA_DIR / "corpora" / "literary_index.sqlite3"))
ZHWIKI_CORPUS_INDEX = Path(os.getenv("ZHWIKI_CORPUS_INDEX", DATA_DIR / "corpora" / "zhwiki_index.sqlite3"))


def main() -> int:
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    args = parse_args()
    app_config = load_app_config()
    tatoeba_source = create_configured_tatoeba_source(
        app_config.tatoeba,
        http_client,
    )
    entries = load_entries(Path(args.input_preview))
    if args.term:
        wanted = set(args.term)
        entries = [entry for entry in entries if str(entry.get("term") or "") in wanted]
    if args.limit > 0:
        entries = entries[: args.limit]

    print(
        f"schema={SCHEMA_VERSION} entries={len(entries)} "
        f"candidate_limit={args.candidate_limit} show_candidates={args.show_candidates}"
    )

    get_hanlp()
    started = time.perf_counter()
    results, stopped = run_preview(entries, args, tatoeba_source)
    elapsed = time.perf_counter() - started
    write_json(Path(args.json), results)
    write_text(
        Path(args.text),
        format_text_report(results, summary_only=args.summary_only, audit_report=args.audit_report),
    )
    write_progress(
        Path(args.progress),
        total=len(entries),
        completed=len(results),
        current="",
        done=True,
        stopped=stopped,
    )
    print(f"wrote={args.json}")
    print(f"wrote={args.text}")
    print(f"seconds={elapsed:.1f}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input-preview",
        default=str(DEFAULT_INPUT_PREVIEW),
        help="Existing sense-split preview JSON used as the audit scope.",
    )
    parser.add_argument("--json", default=str(DEFAULT_OUTPUT_JSON), help="Output JSON report path.")
    parser.add_argument("--text", default=str(DEFAULT_OUTPUT_TEXT), help="Output text report path.")
    parser.add_argument("--progress", help="Progress JSON path. Defaults to <json>.progress.json.")
    parser.add_argument("--stop-file", help="Create this file to stop after currently running entries finish.")
    parser.add_argument("--term", action="append", default=[], help="Restrict to term(s). Repeatable.")
    parser.add_argument("--limit", type=int, default=0, help="Limit input entries for smoke runs.")
    parser.add_argument("--workers", type=int, default=1, help="Concurrent entry workers. Use 1 if HanLP is unstable.")
    parser.add_argument("--candidate-limit", type=int, default=50, help="Scored matches to inspect per lookup term/corpus.")
    parser.add_argument(
        "--query-timeout",
        type=float,
        default=0.0,
        help="Per-SQLite-query timeout in seconds. 0 disables the timeout.",
    )
    parser.add_argument("--show-candidates", type=int, default=5, help="Candidates shown per proposed sense.")
    parser.add_argument(
        "--definition-affinity-weight",
        type=float,
        default=0.0,
        help="Optional English-overlap rank weight. Defaults to 0 so Chinese quality controls ranking.",
    )
    parser.add_argument("--max-diversity-loss", type=float, default=8.0)
    parser.add_argument("--no-tatoeba", action="store_true", help="Skip Tatoeba fallback candidates.")
    parser.add_argument("--summary-only", action="store_true", help="Write a compact text report.")
    parser.add_argument("--audit-report", action="store_true", help="Include aggregate audit buckets in the text report.")
    args = parser.parse_args()
    if not args.progress:
        args.progress = str(Path(args.json).with_suffix(".progress.json"))
    if not args.stop_file:
        args.stop_file = str(Path(args.json).with_suffix(".stop"))
    return args


def load_entries(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def run_preview(
    entries: list[dict[str, Any]],
    args: argparse.Namespace,
    tatoeba_source: TatoebaExampleSource,
) -> tuple[list[dict[str, Any]], bool]:
    output: list[dict[str, Any] | None] = [None] * len(entries)
    progress_path = Path(args.progress)
    stop_path = Path(args.stop_file)
    stopped = False
    write_progress(progress_path, total=len(entries), completed=0, current="", done=False, stopped=False)
    if args.workers <= 1:
        for index, entry in enumerate(entries, start=1):
            if stop_path.exists():
                stopped = True
                print(f"stop requested: {stop_path}")
                break
            term = str(entry.get("term") or "")
            print(f"[{index}/{len(entries)}] preview {term}")
            output[index - 1] = preview_entry(entry, args, tatoeba_source)
            write_progress(
                progress_path,
                total=len(entries),
                completed=len(completed(output)),
                current=term,
                done=False,
                stopped=False,
            )
        return completed(output), stopped

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
        indexed_entries = iter(enumerate(entries, start=1))
        pending: dict[concurrent.futures.Future, tuple[int, dict[str, Any]]] = {}

        def submit_until_full() -> None:
            nonlocal stopped
            while len(pending) < args.workers:
                if stop_path.exists():
                    stopped = True
                    return
                try:
                    index, entry = next(indexed_entries)
                except StopIteration:
                    return
                pending[executor.submit(preview_entry, entry, args, tatoeba_source)] = (index, entry)

        submit_until_full()
        completed_count = 0
        while pending:
            done, _waiting = concurrent.futures.wait(
                pending,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for future in done:
                index, entry = pending.pop(future)
                term = str(entry.get("term") or "")
                output[index - 1] = future.result()
                completed_count += 1
                print(f"[{completed_count}/{len(entries)}] done {term}")
                write_progress(
                    progress_path,
                    total=len(entries),
                    completed=completed_count,
                    current=term,
                    done=False,
                    stopped=stopped,
                )
            submit_until_full()
    return completed(output), stopped


def completed(rows: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    return [row for row in rows if row is not None]


def preview_entry(
    entry: dict[str, Any],
    args: argparse.Namespace,
    tatoeba_source: TatoebaExampleSource,
) -> dict[str, Any]:
    term = str(entry.get("term") or "")
    traditional = str(entry.get("traditional") or term)
    simplified = str(entry.get("simplified") or "")
    bundles = [
        preview_bundle(entry, bundle, args, tatoeba_source)
        for bundle in list(entry.get("bundles") or [])
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "term": term,
        "matched_term": entry.get("matched_term", term),
        "traditional": traditional,
        "simplified": simplified,
        "entry_count": entry.get("entry_count", 0),
        "bundle_count": len(bundles),
        "redirect_patch_count": entry.get("redirect_patch_count", 0),
        "usage_notes": entry.get("usage_notes", {}),
        "studied_only_filtered": entry.get("studied_only_filtered", False),
        "bundles": bundles,
    }


def preview_bundle(
    entry: dict[str, Any],
    bundle: dict[str, Any],
    args: argparse.Namespace,
    tatoeba_source: TatoebaExampleSource,
) -> dict[str, Any]:
    term = str(entry.get("term") or "")
    traditional = str(entry.get("traditional") or term)
    simplified = str(entry.get("simplified") or "")
    current_note_key = str(bundle.get("current_note_key") or "")
    pos = str(bundle.get("pos") or "")
    pos_key = str(bundle.get("pos_key") or pos.casefold())
    pinyin = str(bundle.get("pinyin") or "")
    definitions = definitions_for_bundle(bundle)
    senses = split_definition_senses(definitions)

    disabled_reason = str(bundle.get("split_disabled_reason") or "")
    if pos.casefold() == "character":
        disabled_reason = "Character POS excluded from sense splitting"

    if disabled_reason:
        return disabled_bundle_payload(bundle, disabled_reason, senses)

    cards = build_sense_card_candidates(
        current_note_key=current_note_key,
        traditional=traditional,
        simplified=simplified,
        pos_key=pos_key,
        pinyin=pinyin,
        senses=senses,
    )
    candidates, filter_report = collect_candidates(
        term=term,
        traditional=traditional,
        simplified=simplified,
        pos=pos,
        candidate_limit=args.candidate_limit,
        query_timeout_seconds=args.query_timeout,
        include_tatoeba=not args.no_tatoeba,
        tatoeba_source=tatoeba_source,
    )
    choices = choose_examples_for_senses(
        senses,
        candidates,
        show_candidates=args.show_candidates,
        definition_affinity_weight=args.definition_affinity_weight,
        max_diversity_loss=args.max_diversity_loss,
        candidate_group_order=("general", "literary", "zhwiki", "tatoeba"),
        prefer_candidate_group_order=True,
    )
    choices_by_index = {choice.sense_index: choice for choice in choices}
    decisions = evaluate_sense_decisions(senses, choices)
    decisions_by_index = {decision.sense.sense_index: decision for decision in decisions}
    proposed = []
    for card in cards:
        choice = choices_by_index.get(card.sense_index)
        decision = decisions_by_index.get(card.sense_index)
        proposed.append(
            proposed_payload(
                card=card,
                choice=choice,
                decision=decision,
                multi_sense=len(cards) > 1,
                selection_basis=selection_basis(args.definition_affinity_weight),
            )
        )
    return {
        "current_note_key": current_note_key,
        "pos": pos,
        "pos_key": pos_key,
        "pinyin": pinyin,
        "definition_source": bundle.get("definition_source", ""),
        "source_url": bundle.get("source_url", ""),
        "usage_notes_present": bool(bundle.get("usage_notes_present", False)),
        "split_disabled_reason": "",
        "examples_considered": len(candidates),
        "indexed_examples_considered": sum(1 for item in candidates if item.corpus_group != "tatoeba"),
        "tatoeba_examples_considered": sum(1 for item in candidates if item.corpus_group == "tatoeba"),
        "example_filter_report": filter_report,
        "nearby_pos_evidence": bundle.get("nearby_pos_evidence", {}),
        "sense_decision_counts": decision_counts(proposed),
        "proposed": proposed,
        "anki_overlay": bundle.get("anki_overlay", {}),
    }


def definitions_for_bundle(bundle: dict[str, Any]) -> list[str]:
    proposed = list(bundle.get("proposed") or [])
    definitions = [str(item.get("definition") or "") for item in proposed if str(item.get("definition") or "").strip()]
    if definitions:
        return definitions
    return [str(item) for item in bundle.get("definitions") or []]


def disabled_bundle_payload(
    bundle: dict[str, Any],
    disabled_reason: str,
    senses: tuple,
) -> dict[str, Any]:
    proposed = [
        {
            "sense_index": sense.sense_index,
            "definition": sense.definition,
            "decision": "disabled",
            "decision_reasons": [disabled_reason],
            "note_key": "",
            "preview_tags": ["sense-split-preview", "sense-split-disabled"],
            "split_disabled_reason": disabled_reason,
            "chosen_example": None,
            "fallback_example": None,
            "candidate_examples": {"strict": [], "fallback": []},
        }
        for sense in senses
    ]
    return {
        "current_note_key": bundle.get("current_note_key", ""),
        "pos": bundle.get("pos", ""),
        "pos_key": bundle.get("pos_key", ""),
        "pinyin": bundle.get("pinyin", ""),
        "definition_source": bundle.get("definition_source", ""),
        "source_url": bundle.get("source_url", ""),
        "usage_notes_present": bool(bundle.get("usage_notes_present", False)),
        "split_disabled_reason": disabled_reason,
        "examples_considered": 0,
        "indexed_examples_considered": 0,
        "tatoeba_examples_considered": 0,
        "example_filter_report": {},
        "nearby_pos_evidence": bundle.get("nearby_pos_evidence", {}),
        "sense_decision_counts": decision_counts(proposed),
        "proposed": proposed,
        "anki_overlay": bundle.get("anki_overlay", {}),
    }


def collect_candidates(
    *,
    term: str,
    traditional: str,
    simplified: str,
    pos: str,
    candidate_limit: int,
    query_timeout_seconds: float,
    include_tatoeba: bool,
    tatoeba_source: TatoebaExampleSource,
) -> tuple[list[SenseExampleCandidate], dict[str, Any]]:
    lookup_terms = example_lookup_terms(term, traditional, simplified)
    candidates: list[SenseExampleCandidate] = []
    seen_zh: set[str] = set()
    report: dict[str, Any] = {
        "lookup_terms": lookup_terms,
        "corpora": [],
        "selection_basis": "Chinese sentence quality; English is metadata only",
    }
    for corpus_group, index_path, searcher_cls in corpus_specs():
        corpus_report = {
            "corpus_group": corpus_group,
            "index_path": str(index_path),
            "missing": not index_path.exists(),
            "scored_candidates": 0,
            "accepted_candidates": 0,
            "pos_rejected_candidates": 0,
        }
        if index_path.exists():
            searcher = searcher_cls(
                index_path,
                CorpusSearchSettings(
                    candidate_limit=max(1, candidate_limit),
                    query_timeout_seconds=max(0.0, query_timeout_seconds),
                    parallelism=1,
                    debug=False,
                ),
            )
            for lookup_term in lookup_terms:
                matches = source_balanced_search(searcher, lookup_term, candidate_limit=candidate_limit)
                corpus_report["scored_candidates"] += len(matches)
                for match in matches:
                    if match.zh in seen_zh:
                        continue
                    if not sentence_has_valid_term(match.zh, lookup_term, card_pos=pos):
                        corpus_report["pos_rejected_candidates"] += 1
                        continue
                    seen_zh.add(match.zh)
                    corpus_report["accepted_candidates"] += 1
                    candidates.append(candidate_from_match(match, lookup_term, corpus_group))
        report["corpora"].append(corpus_report)

    if include_tatoeba:
        tatoeba_candidates = collect_tatoeba_candidates(lookup_terms, pos, seen_zh, tatoeba_source)
        candidates.extend(tatoeba_candidates)
        report["tatoeba_scored_candidates"] = len(tatoeba_candidates)
    else:
        report["tatoeba_scored_candidates"] = 0
    return candidates, report


def source_balanced_search(
    searcher: IndexedCorpusSearcher,
    lookup_term: str,
    *,
    candidate_limit: int,
) -> list[Any]:
    """Return top candidates from each corpus key instead of one globally dominated list."""

    try:
        corpus_keys = searcher.corpus_keys()
    except Exception:
        corpus_keys = []
    if not corpus_keys:
        return searcher.search(lookup_term, limit=candidate_limit)

    matches: list[Any] = []
    seen: set[tuple[str, str]] = set()
    per_source_limit = max(1, candidate_limit)
    for corpus_key in corpus_keys:
        for match in searcher.search(lookup_term, limit=per_source_limit, corpus_keys=[corpus_key]):
            identity = (str(getattr(match, "zh", "")), str(getattr(match, "en", "")))
            if identity in seen:
                continue
            seen.add(identity)
            matches.append(match)
    return matches


def corpus_specs() -> list[tuple[str, Path, type[IndexedCorpusSearcher]]]:
    return [
        ("general", GENERAL_CORPUS_INDEX, IndexedCorpusSearcher),
        ("literary", LITERARY_CORPUS_INDEX, IndexedCorpusSearcher),
        ("zhwiki", ZHWIKI_CORPUS_INDEX, ChineseOnlyIndexedCorpusSearcher),
    ]


def candidate_from_match(match: Any, lookup_term: str, corpus_group: str) -> SenseExampleCandidate:
    return SenseExampleCandidate(
        zh=str(match.zh),
        en=str(match.en or ""),
        source=str(getattr(match, "source", "") or corpus_group),
        score=float(getattr(match, "score", 0.0) or 0.0),
        scorer_reasons=tuple(str(reason) for reason in getattr(match, "reasons", ()) or ()),
        ref=str(getattr(match.example, "ref", "") or ""),
        lookup_term=lookup_term,
        corpus_group=corpus_group,
        kind="strict",
        tag="",
        reason=f"accepted by POS filter from {corpus_group}",
        rank_score=float(getattr(match, "score", 0.0) or 0.0),
    )


def collect_tatoeba_candidates(
    lookup_terms: list[str],
    pos: str,
    seen_zh: set[str],
    tatoeba_source: TatoebaExampleSource,
) -> list[SenseExampleCandidate]:
    candidates: list[SenseExampleCandidate] = []
    for lookup_term in lookup_terms:
        try:
            result = tatoeba_source.fetch_best_example(
                lookup_term,
                pos,
                cache_scope="profile:sense-split-preview||language:chinese||template:chinese-vocab-v1",
                language_code="cmn",
            )
        except Exception as exc:
            print(f"  [tatoeba] failed for {lookup_term!r}: {exc}")
            continue
        if not result:
            continue
        zh = str(result.get("text") or "").strip()
        if not zh or zh in seen_zh:
            continue
        seen_zh.add(zh)
        candidates.append(
            SenseExampleCandidate(
                zh=zh,
                en=str(result.get("translation") or ""),
                source="Tatoeba",
                score=60.0,
                scorer_reasons=("tatoeba fallback",),
                ref=str(result.get("id") or ""),
                lookup_term=lookup_term,
                corpus_group="tatoeba",
                kind="fallback",
                reason="Tatoeba fallback candidate",
                rank_score=60.0,
            )
        )
    return candidates


def example_lookup_terms(term: str, traditional: str, simplified: str) -> list[str]:
    variants: list[str] = []
    for value in [term, traditional, simplified]:
        variants.extend(lookup_variants(value))
    return list(dict.fromkeys(value for value in variants if value))


def proposed_payload(
    *,
    card: Any,
    choice: Any,
    decision: SenseDecision | None,
    multi_sense: bool,
    selection_basis: str,
) -> dict[str, Any]:
    chosen = choice.chosen if choice else None
    decision_name = decision.decision if decision else ("review" if multi_sense or chosen is None else "keep")
    reasons = list(decision.reasons) if decision else []
    if chosen is not None and selection_basis not in reasons:
        reasons.append(selection_basis)
    if decision_name == "drop":
        chosen = None
    return {
        "sense_index": card.sense_index,
        "definition": card.definition,
        "decision": decision_name,
        "decision_reasons": reasons,
        "note_key": card.note_key,
        "preview_tags": list(card.preview_tags),
        "split_disabled_reason": "",
        "chosen_example": chosen_payload(chosen, reused=bool(choice and choice.reused), selection_basis=selection_basis),
        "fallback_example": None,
        "candidate_examples": candidate_examples_payload(choice.candidates if choice else ()),
    }


def chosen_payload(candidate: SenseExampleCandidate | None, *, reused: bool, selection_basis: str) -> dict[str, Any] | None:
    if candidate is None:
        return None
    payload = candidate_payload(candidate)
    payload.update(
        {
            "reused": reused,
            "selection_basis": selection_basis,
        }
    )
    return payload


def candidate_examples_payload(candidates: tuple[SenseExampleCandidate, ...]) -> dict[str, list[dict[str, Any]]]:
    strict: list[dict[str, Any]] = []
    fallback: list[dict[str, Any]] = []
    for candidate in candidates:
        target = fallback if candidate.kind == "fallback" else strict
        target.append(candidate_payload(candidate))
    return {"strict": strict, "fallback": fallback}


def candidate_payload(candidate: SenseExampleCandidate) -> dict[str, Any]:
    return {
        "kind": candidate.kind,
        "zh": candidate.zh,
        "en": candidate.en,
        "source": candidate.source,
        "score": round(float(candidate.score), 3),
        "rank_score": round(float(candidate.rank_score), 3),
        "tag": candidate.tag,
        "reason": candidate.reason,
        "affinity_score": round(float(candidate.affinity_score), 3),
        "affinity_reason": candidate.affinity_reason,
        "has_definition_affinity": bool(candidate.has_definition_affinity),
        "scorer_reasons": list(candidate.scorer_reasons),
        "ref": candidate.ref,
        "lookup_term": candidate.lookup_term,
        "corpus_group": candidate.corpus_group,
    }


def selection_basis(definition_affinity_weight: float) -> str:
    if definition_affinity_weight:
        return "Chinese quality score plus weak English-overlap metadata"
    return "Chinese quality score only; English translation not used for ranking"


def decision_counts(proposed: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"keep": 0, "review": 0, "drop": 0, "disabled": 0}
    for item in proposed:
        decision = str(item.get("decision") or "review")
        counts[decision] = counts.get(decision, 0) + 1
    return counts


def write_json(path: Path, data: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_progress(path: Path, *, total: int, completed: int, current: str, done: bool, stopped: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "total": total,
        "completed": completed,
        "current": current,
        "done": done,
        "stopped": stopped,
        "updated_at_epoch": time.time(),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def format_text_report(entries: list[dict[str, Any]], *, summary_only: bool, audit_report: bool = False) -> str:
    lines: list[str] = []
    aggregate = aggregate_counts(entries)
    lines.append("Sense Split Preview v6")
    lines.append(f"entries={len(entries)} bundles={aggregate['bundles']} proposed_senses={aggregate['proposed']}")
    lines.append(
        "decision summary: "
        f"keep={aggregate['keep']} review={aggregate['review']} drop={aggregate['drop']} "
        f"disabled_senses={aggregate['disabled']} disabled_bundles={aggregate['disabled_bundles']}"
    )
    lines.append("selection: Chinese quality score only unless --definition-affinity-weight is set")
    if audit_report:
        lines.extend(format_audit_report(entries))
    if summary_only:
        return "\n".join(lines) + "\n"

    for entry in entries:
        lines.append("")
        lines.append(f"=== {entry.get('term', '')} ===")
        lines.append(
            f"matched={entry.get('matched_term', '')} "
            f"trad={entry.get('traditional', '')} simp={entry.get('simplified') or '(none)'} "
            f"bundles={len(entry.get('bundles') or [])}"
        )
        for bundle in entry.get("bundles") or []:
            lines.append("")
            lines.append(
                f"current: {bundle.get('current_note_key', '')} "
                f"pos={bundle.get('pos', '')} pinyin={bundle.get('pinyin', '')} "
                f"examples_considered={bundle.get('examples_considered', 0)}"
            )
            if bundle.get("split_disabled_reason"):
                lines.append(f"split disabled: {bundle.get('split_disabled_reason')}")
            counts = bundle.get("sense_decision_counts") or {}
            lines.append(
                f"decision summary: keep={counts.get('keep', 0)} "
                f"review={counts.get('review', 0)} drop={counts.get('drop', 0)} "
                f"disabled={counts.get('disabled', 0)}"
            )
            for item in bundle.get("proposed") or []:
                lines.append(f"  sense {item.get('sense_index')} [{item.get('decision')}]: {item.get('definition', '')}")
                reasons = item.get("decision_reasons") or []
                if reasons:
                    lines.append(f"    decision:     {'; '.join(str(reason) for reason in reasons)}")
                lines.append(f"    note key:     {item.get('note_key', '')}")
                chosen = item.get("chosen_example")
                if chosen:
                    lines.append(
                        f"    example:       [{chosen.get('source', '')}/{chosen.get('corpus_group', '')}] "
                        f"{chosen.get('zh', '')}"
                    )
                    lines.append(
                        f"    score:         {chosen.get('score', 0)} rank={chosen.get('rank_score', 0)} "
                        f"reason={chosen.get('reason', '')}"
                    )
                else:
                    lines.append("    example:       (none)")
                candidates = ((item.get("candidate_examples") or {}).get("strict") or [])
                for index, candidate in enumerate(candidates[:5], start=1):
                    lines.append(
                        f"    cand {index}:      [{candidate.get('source', '')}/{candidate.get('corpus_group', '')}] "
                        f"score={candidate.get('score', 0)} {candidate.get('zh', '')}"
                    )
    return "\n".join(lines) + "\n"


def build_audit_buckets(entries: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Return compact audit buckets for preview inspection."""

    buckets: dict[str, list[str]] = {
        "dropped_senses": [],
        "review_senses": [],
        "review_no_example": [],
        "review_single_sense_no_example": [],
        "review_no_scored_examples": [],
        "review_weak_semantic_match": [],
        "review_no_definition_affinity": [],
        "review_reused_examples": [],
        "split_disabled_bundles": [],
        "weak_multi_sense_candidates": [],
        "kept_chinese_only_examples": [],
        "kept_translated_no_definition_affinity": [],
        "reused_examples": [],
    }
    for entry in entries:
        term = str(entry.get("term") or "")
        for bundle in entry.get("bundles") or []:
            pos = str(bundle.get("pos") or "")
            disabled_reason = str(bundle.get("split_disabled_reason") or "")
            if disabled_reason:
                buckets["split_disabled_bundles"].append(f"{term} {pos} | {disabled_reason}")
            for proposed in bundle.get("proposed") or []:
                row = f"{term} {pos} sense {proposed.get('sense_index')}: {proposed.get('definition', '')}"
                reasons = "; ".join(str(reason) for reason in proposed.get("decision_reasons") or [])
                decision = str(proposed.get("decision") or "")
                if decision == "drop":
                    buckets["dropped_senses"].append(row + (" | " + reasons if reasons else ""))
                if decision == "review":
                    buckets["review_senses"].append(row + (" | " + reasons if reasons else ""))
                    chosen = proposed.get("chosen_example") or {}
                    if not chosen:
                        buckets["review_no_example"].append(row + (" | " + reasons if reasons else ""))
                    if "single-sense entry without matched corpus example" in reasons:
                        buckets["review_single_sense_no_example"].append(row)
                    if "no scored examples available" in reasons:
                        buckets["review_no_scored_examples"].append(row)
                    if "weak sense evidence" in reasons:
                        buckets["weak_multi_sense_candidates"].append(row)
                        buckets["review_weak_semantic_match"].append(
                            row + (f" | {chosen.get('source', '')}: {chosen.get('zh', '')}" if chosen else "")
                        )
                    if chosen and not chosen.get("has_definition_affinity", False):
                        buckets["review_no_definition_affinity"].append(
                            row + f" | {chosen.get('source', '')}: {chosen.get('zh', '')}"
                        )
                    if chosen.get("reused"):
                        buckets["review_reused_examples"].append(row + f" | {chosen.get('zh', '')}")
                if decision == "keep":
                    chosen = proposed.get("chosen_example") or {}
                    if chosen and not str(chosen.get("en") or "").strip():
                        buckets["kept_chinese_only_examples"].append(row + f" | {chosen.get('zh', '')}")
                    if chosen and chosen.get("en") and not chosen.get("has_definition_affinity", False):
                        buckets["kept_translated_no_definition_affinity"].append(
                            row + f" | {chosen.get('source', '')}: {chosen.get('zh', '')}"
                        )
                chosen = proposed.get("chosen_example") or {}
                if chosen.get("reused"):
                    buckets["reused_examples"].append(row + f" | {chosen.get('zh', '')}")
    return buckets


def format_audit_report(entries: list[dict[str, Any]], *, sample_limit: int = 20) -> list[str]:
    """Return text lines for aggregate audit buckets."""

    buckets = build_audit_buckets(entries)
    lines = ["", "=== Aggregate Audit ==="]
    for name, values in buckets.items():
        lines.append("")
        lines.append(f"{name}: {len(values)}")
        for value in values[:sample_limit]:
            lines.append(f"  - {value}")
        if len(values) > sample_limit:
            lines.append(f"  ... {len(values) - sample_limit} more")
    return lines


def aggregate_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "bundles": 0,
        "proposed": 0,
        "keep": 0,
        "review": 0,
        "drop": 0,
        "disabled": 0,
        "disabled_bundles": 0,
    }
    for entry in entries:
        for bundle in entry.get("bundles") or []:
            counts["bundles"] += 1
            if bundle.get("split_disabled_reason"):
                counts["disabled_bundles"] += 1
            for item in bundle.get("proposed") or []:
                counts["proposed"] += 1
                decision = str(item.get("decision") or "review")
                counts[decision] = counts.get(decision, 0) + 1
    return counts


if __name__ == "__main__":
    raise SystemExit(main())
