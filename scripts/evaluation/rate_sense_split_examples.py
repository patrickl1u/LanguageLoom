"""Rate sense-split example candidates with an audit-only contextual LLM judge."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.content.examples.sense_matcher import (
    ContextualSense,
    ContextualSenseRating,
    ContextualSenseRaterSettings,
    DEFAULT_RATER_NUM_PREDICT,
    DEFAULT_RATER_SEED,
    DEFAULT_RATER_TEMPERATURE,
    DEFAULT_RATER_TOP_K,
    DEFAULT_RATER_TOP_P,
    OllamaContextualSenseRater,
)
from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient


SCHEMA_VERSION = "v1-contextual-sense-rater"
DEFAULT_INPUT = WORKSPACE_ROOT / "runtime" / "sense_split_studied_candidates_v6_319.json"
DEFAULT_OUTPUT = WORKSPACE_ROOT / "runtime" / "sense_split_contextual_ratings.json"
DEFAULT_CACHE = WORKSPACE_ROOT / "runtime" / "cache" / "sense_split_contextual_ratings_cache.json"


@dataclass(frozen=True)
class RatingTask:
    """One candidate sentence to rate against a bundle's split senses."""

    task_id: str
    term: str
    traditional: str
    simplified: str
    current_note_key: str
    pos: str
    pinyin: str
    candidate: dict[str, Any]
    senses: tuple[ContextualSense, ...]
    source_sense_indices: tuple[int, ...]
    source_kinds: tuple[str, ...]


def main() -> int:
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    args = parse_args()
    entries = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
    tasks = build_rating_tasks(
        entries,
        include_chosen=not args.no_chosen,
        include_displayed_candidates=args.include_displayed_candidates,
        only_problematic=not args.include_all,
        max_candidates_per_sense=args.max_candidates_per_sense,
        terms=set(args.term or []),
    )
    selected = tasks[args.offset:]
    if args.limit > 0:
        selected = selected[:args.limit]

    print(f"tasks={len(tasks)} selected={len(selected)} input={args.input}")
    if args.dry_run:
        for task in selected[: args.dry_run_count]:
            print(json.dumps(task_payload(task), ensure_ascii=False, indent=2))
        return 0

    cache_path = Path(args.cache)
    cache = load_cache(cache_path)
    cache_lock = threading.Lock()
    output_path = Path(args.output)
    ratings: list[dict[str, Any] | None] = [None] * len(selected)
    rater = OllamaContextualSenseRater(
        ContextualSenseRaterSettings(
            model=args.model,
            timeout_seconds=args.timeout,
            temperature=args.temperature,
            top_p=args.top_p,
            top_k=args.top_k,
            seed=args.seed,
            num_predict=args.num_predict,
            thinking=args.thinking,
        ),
        ExternalHttpOllamaClient(
            args.base_url,
            http_client,
        ),
    )
    rater_options = rater_cache_options(args)

    def run_one(index: int, task: RatingTask) -> dict[str, Any]:
        key = cache_key(args.model, task, rater_options=rater_options)
        with cache_lock:
            cached_result = cache.get(key)
        if cached_result is not None:
            return make_output_record(task, cached_result, cached=True)
        result = rate_with_retries(task, rater, retries=args.retries, fail_fast=args.fail_fast)
        if "label_error" not in result:
            with cache_lock:
                cache[key] = result
                save_cache(cache_path, cache)
        return make_output_record(task, result, cached=False)

    started = time.perf_counter()
    if args.workers <= 1:
        for index, task in enumerate(selected, start=1):
            print(f"[{index}/{len(selected)}] rating {task.term} {task.pos} {task.candidate.get('source')}")
            ratings[index - 1] = run_one(index - 1, task)
            save_output(output_path, completed_records(ratings))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
            pending = {
                executor.submit(run_one, index, task): (index, task)
                for index, task in enumerate(selected, start=1)
            }
            for future in concurrent.futures.as_completed(pending):
                index, task = pending[future]
                ratings[index - 1] = future.result()
                print(f"[{index}/{len(selected)}] done {task.term} {task.pos} {task.candidate.get('source')}")
                save_output(output_path, completed_records(ratings))

    elapsed = time.perf_counter() - started
    final_records = completed_records(ratings)
    save_output(output_path, final_records)
    print(f"wrote={output_path} records={len(final_records)} seconds={elapsed:.1f}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="Sense-split preview JSON to rate.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Output JSON path for rating records.")
    parser.add_argument("--cache", default=str(DEFAULT_CACHE), help="Cache JSON path for model ratings.")
    parser.add_argument("--model", default="qwen3:14b", help="Ollama model name.")
    parser.add_argument("--base-url", default="http://localhost:11434", help="Ollama base URL.")
    parser.add_argument("--timeout", type=int, default=180, help="Ollama request timeout seconds.")
    parser.add_argument("--temperature", type=float, default=DEFAULT_RATER_TEMPERATURE)
    parser.add_argument("--top-p", type=float, default=DEFAULT_RATER_TOP_P)
    parser.add_argument("--top-k", type=int, default=DEFAULT_RATER_TOP_K)
    parser.add_argument("--seed", type=int, default=DEFAULT_RATER_SEED)
    parser.add_argument("--num-predict", type=int, default=DEFAULT_RATER_NUM_PREDICT)
    parser.add_argument(
        "--thinking",
        action="store_true",
        help="Allow Qwen3 thinking mode. By default the script requests /no_think for deterministic JSON rating.",
    )
    parser.add_argument("--retries", type=int, default=1, help="Retries after model/request errors.")
    parser.add_argument("--fail-fast", action="store_true", help="Raise instead of writing an error record.")
    parser.add_argument("--workers", type=int, default=1, help="Concurrent Ollama requests. Use 2+ cautiously.")
    parser.add_argument("--limit", type=int, default=0, help="Maximum selected tasks to rate.")
    parser.add_argument("--offset", type=int, default=0, help="Task offset for resumable batches.")
    parser.add_argument("--term", action="append", default=[], help="Restrict to term(s). Repeatable.")
    parser.add_argument("--include-all", action="store_true", help="Rate all non-drop senses, not only problematic ones.")
    parser.add_argument("--no-chosen", action="store_true", help="Do not rate chosen_example entries.")
    parser.add_argument(
        "--include-displayed-candidates",
        action="store_true",
        help="Also rate candidate_examples from --show-candidates output. This can create many model calls.",
    )
    parser.add_argument(
        "--max-candidates-per-sense",
        type=int,
        default=3,
        help="Displayed candidates to rate per sense/group. Use 0 for all.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print task payloads without calling Ollama.")
    parser.add_argument("--dry-run-count", type=int, default=3, help="Task payloads to print in dry-run mode.")
    args = parser.parse_args()
    if args.top_k < 1:
        parser.error("--top-k must be >= 1")
    if args.num_predict < 1:
        parser.error("--num-predict must be >= 1")
    return args


def build_rating_tasks(
    entries: list[dict[str, Any]],
    *,
    include_chosen: bool,
    include_displayed_candidates: bool,
    only_problematic: bool,
    max_candidates_per_sense: int,
    terms: set[str] | None = None,
) -> list[RatingTask]:
    """Build de-duplicated contextual rating tasks from preview JSON."""

    tasks: dict[str, RatingTask] = {}
    wanted_terms = terms or set()
    for entry in entries:
        term = str(entry.get("term") or "")
        if wanted_terms and term not in wanted_terms:
            continue
        for bundle in entry.get("bundles", []):
            if bundle.get("split_disabled_reason"):
                continue
            proposed = list(bundle.get("proposed") or [])
            senses = tuple(
                ContextualSense(index=int(item.get("sense_index")), definition=str(item.get("definition") or ""))
                for item in proposed
                if item.get("sense_index") is not None
            )
            if not senses:
                continue
            for item in proposed:
                if item.get("decision") == "drop":
                    continue
                if only_problematic and not is_problematic_proposed(item):
                    continue
                sense_index = int(item.get("sense_index"))
                if include_chosen:
                    chosen = item.get("chosen_example")
                    if chosen:
                        add_task(
                            tasks,
                            entry=entry,
                            bundle=bundle,
                            senses=senses,
                            source_sense_index=sense_index,
                            source_kind="chosen",
                            candidate=chosen_candidate_payload(chosen),
                        )
                if include_displayed_candidates:
                    candidate_examples = item.get("candidate_examples") or {}
                    for group in ["strict", "fallback"]:
                        candidates = list(candidate_examples.get(group) or [])
                        if max_candidates_per_sense > 0:
                            candidates = candidates[:max_candidates_per_sense]
                        for candidate in candidates:
                            add_task(
                                tasks,
                                entry=entry,
                                bundle=bundle,
                                senses=senses,
                                source_sense_index=sense_index,
                                source_kind=group,
                                candidate=dict(candidate),
                            )
    return list(tasks.values())


def is_problematic_proposed(item: dict[str, Any]) -> bool:
    """Return whether a proposed sense needs contextual rating by default."""
    if item.get("decision") == "review":
        return True
    chosen = item.get("chosen_example") or {}
    if item.get("decision") == "keep" and chosen:
        if not str(chosen.get("en") or "").strip():
            return True
        if not chosen.get("has_definition_affinity", True):
            return True
    return False


def add_task(
    tasks: dict[str, RatingTask],
    *,
    entry: dict[str, Any],
    bundle: dict[str, Any],
    senses: tuple[ContextualSense, ...],
    source_sense_index: int,
    source_kind: str,
    candidate: dict[str, Any],
) -> None:
    """Add or merge a candidate rating task."""
    zh = str(candidate.get("zh") or "").strip()
    if not zh:
        return
    normalized = normalized_candidate(candidate)
    identity = task_identity(bundle, normalized, senses)
    existing = tasks.get(identity)
    if existing:
        tasks[identity] = RatingTask(
            task_id=existing.task_id,
            term=existing.term,
            traditional=existing.traditional,
            simplified=existing.simplified,
            current_note_key=existing.current_note_key,
            pos=existing.pos,
            pinyin=existing.pinyin,
            candidate=existing.candidate,
            senses=existing.senses,
            source_sense_indices=tuple(sorted({*existing.source_sense_indices, source_sense_index})),
            source_kinds=tuple(sorted({*existing.source_kinds, source_kind})),
        )
        return
    task_id = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16]
    tasks[identity] = RatingTask(
        task_id=task_id,
        term=str(entry.get("term") or ""),
        traditional=str(entry.get("traditional") or ""),
        simplified=str(entry.get("simplified") or ""),
        current_note_key=str(bundle.get("current_note_key") or ""),
        pos=str(bundle.get("pos") or ""),
        pinyin=str(bundle.get("pinyin") or ""),
        candidate=normalized,
        senses=senses,
        source_sense_indices=(source_sense_index,),
        source_kinds=(source_kind,),
    )


def chosen_candidate_payload(chosen: dict[str, Any]) -> dict[str, Any]:
    """Return a candidate payload with the same shape as displayed candidates."""
    return {
        "zh": chosen.get("zh", ""),
        "en": chosen.get("en", ""),
        "source": chosen.get("source", ""),
        "score": chosen.get("score", 0.0),
        "rank_score": chosen.get("score", 0.0),
        "reason": chosen.get("reason", ""),
        "affinity_score": chosen.get("affinity_score", 0.0),
        "has_definition_affinity": chosen.get("has_definition_affinity", False),
        "scorer_reasons": chosen.get("scorer_reasons", []),
    }


def normalized_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    """Return stable candidate fields used by model payloads and output records."""
    return {
        "zh": str(candidate.get("zh") or "").strip(),
        "en": str(candidate.get("en") or "").strip(),
        "source": str(candidate.get("source") or "").strip(),
        "kind": str(candidate.get("kind") or "").strip(),
        "tag": str(candidate.get("tag") or "").strip(),
        "score": candidate.get("score", 0.0),
        "rank_score": candidate.get("rank_score", candidate.get("score", 0.0)),
        "reason": str(candidate.get("reason") or "").strip(),
        "affinity_reason": str(candidate.get("affinity_reason") or "").strip(),
        "has_definition_affinity": bool(candidate.get("has_definition_affinity", False)),
        "scorer_reasons": list(candidate.get("scorer_reasons") or []),
    }


def task_identity(
    bundle: dict[str, Any],
    candidate: dict[str, Any],
    senses: tuple[ContextualSense, ...],
) -> str:
    """Return a stable de-duplication identity for a rating task."""
    payload = {
        "current_note_key": bundle.get("current_note_key", ""),
        "zh": candidate.get("zh", ""),
        "en": candidate.get("en", ""),
        "source": candidate.get("source", ""),
        "senses": [asdict(sense) for sense in senses],
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def task_payload(task: RatingTask) -> dict[str, Any]:
    """Return JSON-serializable task data."""
    return {
        "task_id": task.task_id,
        "term": task.term,
        "traditional": task.traditional,
        "simplified": task.simplified,
        "current_note_key": task.current_note_key,
        "pos": task.pos,
        "pinyin": task.pinyin,
        "candidate": task.candidate,
        "senses": [asdict(sense) for sense in task.senses],
        "source_sense_indices": list(task.source_sense_indices),
        "source_kinds": list(task.source_kinds),
    }


def rate_with_retries(task: RatingTask, rater: Any, *, retries: int, fail_fast: bool) -> dict[str, Any]:
    """Rate one task, returning a normalized result or error record."""
    errors: list[str] = []
    for attempt in range(retries + 1):
        try:
            rating = rater.rate(
                term=task.traditional or task.term,
                simplified=task.simplified,
                pos=task.pos,
                pinyin=task.pinyin,
                sentence=task.candidate["zh"],
                existing_translation=task.candidate.get("en", ""),
                source=task.candidate.get("source", ""),
                senses=task.senses,
            )
            return rating_payload(rating)
        except Exception as exc:
            errors.append(str(exc))
            if attempt < retries:
                time.sleep(min(2.0, 0.5 * (attempt + 1)))
    message = errors[-1] if errors else "unknown rating error"
    if fail_fast:
        raise RuntimeError(message)
    return failed_rating_payload(message)


def rating_payload(rating: ContextualSenseRating) -> dict[str, Any]:
    """Return JSON-serializable rating data."""
    return {
        "decision": rating.decision,
        "confidence": rating.confidence,
        "sense_score": rating.sense_score,
        "pos_score": rating.pos_score,
        "usefulness_score": rating.usefulness_score,
        "contextual_meaning_en": rating.contextual_meaning_en,
        "matched_sense_indices": list(rating.matched_sense_indices),
        "best_sense_index": rating.best_sense_index,
        "reason": rating.reason,
    }


def failed_rating_payload(error: str) -> dict[str, Any]:
    """Return a recoverable rating failure record."""
    return {
        "decision": "error",
        "confidence": 0.0,
        "sense_score": 0.0,
        "pos_score": 0.0,
        "usefulness_score": 0.0,
        "contextual_meaning_en": "",
        "matched_sense_indices": [],
        "best_sense_index": None,
        "reason": "rating failed; manual review required",
        "label_error": error[:1000],
    }


def make_output_record(task: RatingTask, rating: dict[str, Any], *, cached: bool) -> dict[str, Any]:
    """Return one output record."""
    return {
        "task": task_payload(task),
        "rating": rating,
        "cached": cached,
    }


def rater_cache_options(args: argparse.Namespace) -> dict[str, Any]:
    """Return rater settings that affect model output."""

    return {
        "temperature": args.temperature,
        "top_p": args.top_p,
        "top_k": args.top_k,
        "seed": args.seed,
        "num_predict": args.num_predict,
        "thinking": args.thinking,
    }


def cache_key(
    model: str,
    task: RatingTask,
    *,
    rater_options: dict[str, Any] | None = None,
) -> str:
    """Return a stable cache key for one task/model/schema."""
    payload = {
        "schema": SCHEMA_VERSION,
        "model": model,
        "rater_options": rater_options or {},
        "term": task.traditional or task.term,
        "simplified": task.simplified,
        "pos": task.pos,
        "pinyin": task.pinyin,
        "sentence": task.candidate.get("zh", ""),
        "existing_translation": task.candidate.get("en", ""),
        "source": task.candidate.get("source", ""),
        "senses": [asdict(sense) for sense in task.senses],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_cache(path: Path) -> dict[str, dict[str, Any]]:
    """Load a JSON cache, returning an empty cache on absent/corrupt data."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_cache(path: Path, cache: dict[str, dict[str, Any]]) -> None:
    """Write the rating cache."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def save_output(path: Path, records: list[dict[str, Any]]) -> None:
    """Write output records."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


def completed_records(records: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    """Return completed records in original order."""
    return [record for record in records if record is not None]


if __name__ == "__main__":
    raise SystemExit(main())
