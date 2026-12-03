"""Benchmark sense splitting, corpus lookup, and contextual sense rating.

The script is read-only. It searches configured corpus indexes, runs the current
sense-split suggestion logic, and optionally calls the contextual Ollama rater.

Input JSONL/JSON examples:

{"id": "case-1", "term": "word", "pos": "Verb", "definitions": ["1. to approve\n2. to identify with"], "expected_sense_count": 2}
{"id": "case-2", "term": "word", "pos": "Verb", "definitions": ["to approve", "to identify with"], "labels": [{"zh": "candidate sentence", "sense_index": 1}]}

Without labels, the report still shows candidate coverage and timing, but rating
accuracy is reported as unlabeled.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import platform
import re
import sys
import time
import requests
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from scripts import WORKSPACE_ROOT

from anki_builder_app.deck_content.sense_split import (
    DefinitionSense,
    SenseExampleCandidate,
    choose_examples_for_senses,
    evaluate_sense_decisions,
    split_definition_senses,
)
from anki_builder_app.deck_content.bundles import build_bundles
from anki_builder_app.content.corpora.hanlp_filter import card_pos_to_ctb, find_term_match, get_hanlp
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
)
from anki_builder_app.content.corpora.models import Example
from anki_builder_app.content.corpora.scoring import score_chinese_only_example
from anki_builder_app.content.dictionaries import entries as dictionary_entries
from anki_builder_app.content.dictionaries.chinese import resolve_entries
from anki_builder_app.content.dictionaries.kaikki import ChineseKaikkiSource, KaikkiSettings
from anki_builder_app.configuration.runtime import load_app_config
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
from anki_builder_app.content.examples.metadata import anki_example_field_metadata
from anki_builder_app.content.llm.sense_fallback.cache import (
    SenseFallbackCacheRegistry,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT,
    DEFAULT_SENSE_FALLBACK_MODEL,
    DEFAULT_SENSE_FALLBACK_NUM_CTX,
    DEFAULT_SENSE_FALLBACK_NUM_PREDICT,
    DEFAULT_SENSE_FALLBACK_SEED,
    DEFAULT_SENSE_FALLBACK_TEMPERATURE,
    DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS,
    DEFAULT_SENSE_FALLBACK_TOP_K,
    DEFAULT_SENSE_FALLBACK_TOP_P,
    ExampleGenerationResult,
    ExampleJudgementResult,
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
    LlmExampleTask,
    LlmFallbackSense,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
    SenseFallbackConfig,
)
from anki_builder_app.content.llm.sense_fallback.service import (
    create_ollama_sense_fallback_service,
)
from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
    external_call_failure_details,
)
from anki_builder_app.external.http import (
    ExternalHttpClient,
    ExternalHttpRequest,
)
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.languages.chinese.script import lookup_variants
from anki_builder_app.persistence.atomic_file import write_text_atomic


SCHEMA_VERSION = "v4-contextual-best-sense-benchmark"
CORPUS_PROVIDER_CONTRACT_VERSION = "v1-corpus-example-provider-probe"
DATA_DIR = Path(os.getenv("ANKI_BUILDER_DATA_DIR", WORKSPACE_ROOT / "data"))
DEFAULT_INPUT = WORKSPACE_ROOT / "tests" / "fixtures" / "sense_split_gold_sample.jsonl"
DEFAULT_JSON = WORKSPACE_ROOT / "runtime" / "sense_split_pipeline_benchmark.json"
DEFAULT_MARKDOWN = WORKSPACE_ROOT / "runtime" / "sense_split_pipeline_benchmark.md"
DEFAULT_OPUS_CACHE_DIR = WORKSPACE_ROOT / "runtime" / "sense_split_opus_query_cache"
DEFAULT_RATER_CACHE = WORKSPACE_ROOT / "runtime" / "cache" / "sense_split_benchmark_contextual_ratings_cache.json"
DEFAULT_OPUS_CORPORA = ("MultiUN", "News-Commentary11", "OpenSubtitles")
OPUS_CQP_URL = "https://opus.nlpl.eu/bin/opuscqp.pl"
DEFAULT_RATER_MIN_CONFIDENCE = 0.85
DEFAULT_RATER_MIN_SENSE_SCORE = 0.85
DEFAULT_RATER_MIN_POS_SCORE = 0.75
DEFAULT_RATER_MIN_USEFULNESS_SCORE = 0.65

_OPUS_RESULT_RE = re.compile(
    r'<div class="result">(?P<body>.*?)</div>\s*</body>',
    re.IGNORECASE | re.DOTALL,
)
_OPUS_HITS_RE = re.compile(r"<b>(?P<hits>\d+)</b>\s+hits found", re.IGNORECASE)
_OPUS_ROW_RE = re.compile(
    r"<tr><td>(?P<ref>.*?)</td>\s*<td>(?P<sentence>.*?)</td></tr>",
    re.IGNORECASE | re.DOTALL,
)
_OPUS_ALIGNED_ROW_RE = re.compile(
    r"<tr><td>(?P<ref>.*?)</td>\s*<td>(?P<en>.*?)</td></tr>\s*"
    r"<tr><th>zh</th><td[^>]*>(?P<zh>.*?)</td></tr>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_CJK_CHAR = r"[\u3400-\u9fff]"
_CJK_CLOSE_PUNCT = "，。！？；：、）】》」』”"
_CJK_OPEN_PUNCT = "（【《「『“"
_LIST_PREFIX_RE = re.compile(r"^\s*(?:\d+|[一二三四五六七八九十]+|[①-⑳⑴-⒇㈠-㈩])\s*(?:[、.)．]|$)")
_EN_SPLIT_RE = re.compile(r";|,|/|\bor\b|\band\b", re.IGNORECASE)
_PAREN_RE = re.compile(r"\([^)]*\)")
_EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z' -]{1,48}")
_LOW_VALUE_EN_QUERIES = {
    "able",
    "against",
    "chiefly",
    "especially",
    "figurative",
    "formal",
    "literary",
    "neologism",
    "one",
    "oneself",
    "rare",
    "slang",
    "something",
    "somewhere",
    "the",
    "used",
    "usually",
}


@dataclass(frozen=True)
class ExampleLabel:
    """Expected contextual sense label for one candidate sentence."""

    zh: str
    sense_index: int
    decision: str = "accept"


@dataclass(frozen=True)
class BenchmarkCase:
    """One benchmark/gold-set row."""

    case_id: str
    term: str
    traditional: str
    simplified: str
    pos: str
    pinyin: str
    definitions: tuple[str, ...]
    definition_source: str = "input"
    definition_matched_term: str = ""
    definition_lookup_seconds: float = 0.0
    expected_sense_count: int | None = None
    search_cues: tuple[str, ...] = ()
    labels: tuple[ExampleLabel, ...] = ()


@dataclass(frozen=True)
class CorpusSource:
    """Configured SQLite corpus source."""

    label: str
    index_path: Path
    searcher_cls: type[IndexedCorpusSearcher] = IndexedCorpusSearcher
    latency_class: str = "sync"
    source_type: str = "sqlite_index"


@dataclass(frozen=True)
class OpusCwbSource:
    """Configured OPUS CWB search source for benchmark-only probing."""

    label: str
    latency_class: str
    corpora: tuple[str, ...]
    cache_dir: Path
    base_url: str
    showmax: int
    delay: float
    timeout: float
    user_agent: str
    include_cue_queries: bool
    english_bridge: bool
    english_queries: tuple[str, ...]
    max_english_queries: int
    max_candidates: int
    http_client: ExternalHttpClient = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.base_url.strip():
            raise ValueError("OPUS CWB base_url is required")
        if self.showmax < 1:
            raise ValueError("OPUS CWB showmax must be positive")
        if not math.isfinite(self.delay) or self.delay < 0:
            raise ValueError("OPUS CWB delay must be non-negative and finite")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("OPUS CWB timeout must be positive and finite")
        if not self.user_agent.strip():
            raise ValueError("OPUS CWB user_agent is required")
        if self.max_english_queries < 1 or self.max_candidates < 1:
            raise ValueError("OPUS CWB candidate limits must be positive")


BenchmarkSource = CorpusSource | OpusCwbSource


@dataclass(frozen=True)
class OpusHit:
    """One parsed OPUS CWB hit."""

    corpus: str
    query: str
    ref: str
    zh: str
    total_hits: int
    mode: str = "zh"
    en: str = ""


@dataclass(frozen=True)
class PosFilterConfig:
    """Configured candidate term/POS filter for the benchmark run."""

    requested: str
    effective: str
    hanlp_available: bool
    fallback_on_error: bool
    load_seconds: float
    reason: str = ""


@dataclass(frozen=True)
class CandidateFilterResult:
    """One candidate filter decision."""

    accepted: bool
    status: str
    tag: str = ""
    mode: str = ""
    error: str = ""


@dataclass(frozen=True)
class ActiveCorpusGateResult:
    """Deterministic final gate before a corpus example can become active."""

    accepted: bool
    status: str
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class BenchmarkRaterThresholds:
    """Conservative contextual rating thresholds for benchmark auto-activation."""

    min_confidence: float = DEFAULT_RATER_MIN_CONFIDENCE
    min_sense_score: float = DEFAULT_RATER_MIN_SENSE_SCORE
    min_pos_score: float = DEFAULT_RATER_MIN_POS_SCORE
    min_usefulness_score: float = DEFAULT_RATER_MIN_USEFULNESS_SCORE


class BenchmarkProviderLogger:
    """No-op provider logger for benchmark-local provider calls."""

    def record(self, event_type: str, *, context: Any, details: dict[str, Any] | None = None) -> None:
        del event_type, context, details


def main() -> int:
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    args = parse_args()
    app_config = load_app_config()
    kaikki_source = ChineseKaikkiSource(
        KaikkiSettings(
            verify_ssl=app_config.dictionary.kaikki_verify_ssl,
            timeout_seconds=app_config.dictionary.kaikki_timeout_seconds,
        ),
        http_client,
    )
    os.environ["CORPUS_SEARCH_IMMUTABLE_INDEXES"] = "1" if args.sqlite_immutable else "0"
    cases = load_cases(Path(args.input), allow_missing_definitions=args.kaikki_definitions != "off")
    if args.term:
        wanted = set(args.term)
        cases = [case for case in cases if case.term in wanted or case.traditional in wanted or case.simplified in wanted]
    if args.limit > 0:
        cases = cases[: args.limit]
    if not cases:
        raise SystemExit("no benchmark cases selected")

    started = time.perf_counter()
    if args.kaikki_definitions != "off":
        cases = apply_kaikki_definitions(cases, args, kaikki_source)
        missing = [case.case_id for case in cases if not case.definitions]
        if missing:
            raise SystemExit(f"missing definitions after Kaikki lookup: {', '.join(missing)}")

    sources = configured_sources(args, http_client)
    pos_filter = configure_pos_filter(args)
    if args.progress:
        print(
            "  [pos-filter] "
            f"requested={pos_filter.requested} effective={pos_filter.effective} "
            f"hanlp_available={pos_filter.hanlp_available} "
            f"seconds={pos_filter.load_seconds} reason={pos_filter.reason or '-'}",
            flush=True,
        )
    rater = create_benchmark_rater_provider(args, cases, http_client) if args.run_rater else None
    rater_cache_path = Path(args.rater_cache) if rater is not None and args.rater_cache else None
    rater_cache = load_rater_cache(rater_cache_path) if rater_cache_path is not None else None
    fallback_provider = (
        create_benchmark_fallback_provider(args, http_client)
        if args.run_fallback
        else None
    )

    case_reports = []
    required_case_runs = args.repeat * len(cases)
    case_run_count = 0
    repeat_index = 1
    while True:
        for index, case in enumerate(cases, start=1):
            elapsed = time.perf_counter() - started
            if should_stop_benchmark(case_run_count, required_case_runs, elapsed, args):
                break
            header = (
                f"[cycle={repeat_index} case={index}/{len(cases)} run={case_run_count + 1}]"
                if args.min_duration_seconds or args.max_duration_seconds
                else f"[{repeat_index}/{args.repeat} {index}/{len(cases)} run={case_run_count + 1}]"
            )
            print(
                f"{header} {case.case_id} {case.term}",
                flush=True,
            )
            case_reports.append(
                run_case(
                    case,
                    sources,
                    args,
                    rater,
                    fallback_provider,
                    pos_filter,
                    repeat_index=repeat_index,
                    rater_cache=rater_cache,
                    rater_cache_path=rater_cache_path,
                )
            )
            case_run_count += 1
        elapsed = time.perf_counter() - started
        if should_stop_benchmark(case_run_count, required_case_runs, elapsed, args):
            break
        repeat_index += 1
    elapsed = time.perf_counter() - started

    report = build_report(args, sources, case_reports, elapsed, pos_filter)
    write_json(Path(args.json), report)
    write_text(Path(args.markdown), format_markdown(report))
    print(f"wrote={args.json}")
    print(f"wrote={args.markdown}")
    print(f"seconds={elapsed:.3f}")
    gates = report.get("acceptance_gates") or {}
    if args.enforce_acceptance_gates and not gates.get("passed", True):
        failed = ", ".join(check.get("name", "") for check in gates.get("failed_checks") or [])
        print(f"acceptance_gates=failed failed_checks={failed}")
        return 2
    return 0


def should_stop_benchmark(
    case_run_count: int,
    required_case_runs: int,
    elapsed_seconds: float,
    args: argparse.Namespace,
) -> bool:
    """Return whether no more benchmark cases should be started."""

    if case_run_count < required_case_runs:
        return False
    if args.max_duration_seconds and elapsed_seconds >= args.max_duration_seconds:
        return True
    if args.min_duration_seconds and elapsed_seconds < args.min_duration_seconds:
        return False
    return True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        default=str(DEFAULT_INPUT),
        help="Benchmark cases as JSONL or JSON array/object with a cases key.",
    )
    parser.add_argument("--json", default=str(DEFAULT_JSON), help="Output JSON report path.")
    parser.add_argument("--markdown", default=str(DEFAULT_MARKDOWN), help="Output Markdown report path.")
    parser.add_argument(
        "--preset",
        choices=("fast-local", "local-rater", "local-fallback", "background-audit", "pressure-90"),
        default="",
        help="Apply a benchmark command preset unless explicit flags override the preset value.",
    )
    parser.add_argument(
        "--acceptance-profile",
        choices=("exploratory", "regression", "strict"),
        default="exploratory",
        help="Apply benchmark acceptance-gate defaults unless explicit threshold flags override them.",
    )
    parser.add_argument("--term", action="append", default=[], help="Restrict to term/traditional/simplified value. Repeatable.")
    parser.add_argument("--limit", type=int, default=0, help="Limit selected cases for smoke runs.")
    parser.add_argument("--repeat", type=int, default=1, help="Repeat selected cases to compare cold/warm timing.")
    parser.add_argument(
        "--min-duration-seconds",
        type=float,
        default=0.0,
        help="Continue running selected cases until at least this many elapsed seconds.",
    )
    parser.add_argument(
        "--max-duration-seconds",
        type=float,
        default=0.0,
        help="Stop starting new cases after this many elapsed seconds. 0 means no max.",
    )
    parser.add_argument(
        "--kaikki-definitions",
        choices=("off", "missing", "replace"),
        default="off",
        help="Fetch definitions from Kaikki for missing cases, or replace input definitions for all selected cases.",
    )
    parser.add_argument(
        "--kaikki-max-definitions",
        type=int,
        default=8,
        help="Maximum Kaikki definitions to keep per case when --kaikki-definitions is enabled.",
    )
    parser.add_argument(
        "--sources",
        default="general,literary,zhwiki,mnbvc",
        help="Comma-separated built-in source labels. Use opus to enable cached OPUS CWB probing.",
    )
    parser.add_argument("--general-index", default=str(DATA_DIR / "corpora" / "general_index.sqlite3"))
    parser.add_argument("--literary-index", default=str(DATA_DIR / "corpora" / "literary_index.sqlite3"))
    parser.add_argument("--zhwiki-index", default=str(DATA_DIR / "corpora" / "zhwiki_index.sqlite3"))
    parser.add_argument(
        "--mnbvc-index",
        default=os.getenv("MNBVC_CORPUS_INDEX", str(DATA_DIR / "corpora" / "mnbvc_index.sqlite3")),
        help="MNBVC SQLite index path. Included only when --sources includes mnbvc.",
    )
    parser.add_argument(
        "--opus-local-index",
        default=os.getenv("OPUS_CORPUS_INDEX", str(DATA_DIR / "corpora" / "opus_index.sqlite3")),
        help="Local indexed OPUS SQLite path. Included only when --sources includes opus-local.",
    )
    parser.add_argument(
        "--wmt-index",
        default=os.getenv("WMT_CORPUS_INDEX", str(DATA_DIR / "corpora" / "wmt_index.sqlite3")),
        help="Local indexed WMT SQLite path. Included only when --sources includes wmt.",
    )
    parser.add_argument(
        "--custom-index",
        action="append",
        default=[],
        metavar="LABEL=PATH",
        help="Add an extra IndexedCorpusSearcher source. Repeatable.",
    )
    parser.add_argument(
        "--opus-cache-dir",
        default=str(DEFAULT_OPUS_CACHE_DIR),
        help="Directory for cached OPUS CWB HTML responses when --sources includes opus.",
    )
    parser.add_argument(
        "--opus-corpus",
        action="append",
        default=[],
        help="OPUS CWB corpus name. Repeatable. Defaults to MultiUN, News-Commentary11, OpenSubtitles.",
    )
    parser.add_argument("--opus-base-url", default=OPUS_CQP_URL, help="OPUS CWB search endpoint.")
    parser.add_argument("--opus-showmax", type=int, default=25, help="Max OPUS hits per corpus/query.")
    parser.add_argument("--opus-delay", type=float, default=0.5, help="Delay after uncached OPUS requests.")
    parser.add_argument("--opus-timeout", type=float, default=30.0, help="OPUS request timeout in seconds.")
    parser.add_argument("--opus-user-agent", default="anki-builder-sense-split-benchmark/1.0")
    parser.add_argument(
        "--opus-include-cue-queries",
        action="store_true",
        help="Also query case search cues when fixture rows provide them.",
    )
    parser.add_argument(
        "--opus-english-bridge",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Also search English definition cues and parse aligned Chinese rows.",
    )
    parser.add_argument(
        "--opus-english-query",
        action="append",
        default=[],
        help="Manual English bridge query. Repeatable.",
    )
    parser.add_argument(
        "--opus-max-english-queries",
        type=int,
        default=6,
        help="Maximum English bridge queries per case.",
    )
    parser.add_argument("--opus-max-candidates", type=int, default=8, help="Ranked OPUS candidates kept per case.")
    parser.add_argument("--candidate-limit", type=int, default=25, help="Matches requested per term/source search.")
    parser.add_argument("--max-results-per-source", type=int, default=50, help="Accepted POS-valid candidates kept per source.")
    parser.add_argument("--show-candidates", type=int, default=5, help="Candidates retained per proposed sense in output.")
    parser.add_argument(
        "--provider-probe-candidates",
        type=int,
        default=8,
        help="Ranked generic corpus-provider candidates retained per case for future add/edit lookup analysis.",
    )
    parser.add_argument(
        "--enforce-acceptance-gates",
        action="store_true",
        help="Return exit code 2 when benchmark acceptance gates fail.",
    )
    parser.add_argument(
        "--max-false-active",
        type=int,
        default=0,
        help="Maximum allowed active write outcomes for gold reject labels.",
    )
    parser.add_argument(
        "--max-suspended-unresolved-rate",
        type=float,
        default=1.0,
        help="Maximum allowed suspended_unresolved / total write outcome rate.",
    )
    parser.add_argument(
        "--max-query-timeout-reports",
        type=int,
        default=-1,
        help="Maximum allowed source query timeout reports. -1 disables this gate.",
    )
    parser.add_argument(
        "--min-active-labeled-accuracy",
        type=float,
        default=0.0,
        help="Minimum required labeled active write accuracy when labeled active outcomes exist.",
    )
    parser.add_argument(
        "--max-drop-candidates-without-approval",
        type=int,
        default=0,
        help="Maximum allowed write outcomes marked as drop candidates without reviewed approval.",
    )
    parser.add_argument(
        "--max-drop-decision-rate",
        type=float,
        default=1.0,
        help="Maximum allowed heuristic drop decision rate.",
    )
    parser.add_argument(
        "--max-case-timeouts",
        type=int,
        default=-1,
        help="Maximum allowed case timeout count. -1 disables this gate.",
    )
    parser.add_argument(
        "--max-fallback-error-count",
        type=int,
        default=-1,
        help="Maximum allowed fallback generation/judgement error count. -1 disables this gate.",
    )
    parser.add_argument(
        "--min-split-family-created-rate",
        type=float,
        default=0.0,
        help="Minimum required strict split-family write outcome coverage.",
    )
    parser.add_argument(
        "--min-fallback-selected-rate",
        type=float,
        default=0.0,
        help="Minimum selected fallback / attempted fallback rate when fallback attempts exist.",
    )
    parser.add_argument(
        "--source-scheduling",
        choices=("sequential", "background"),
        default="sequential",
        help="Run batch_background sources concurrently with sync/interactive sources for timing simulation.",
    )
    parser.add_argument(
        "--background-workers",
        type=int,
        default=2,
        help="Maximum background source workers when --source-scheduling=background.",
    )
    parser.add_argument(
        "--background-wait-seconds",
        type=float,
        default=0.0,
        help="Seconds to wait for background sources after foreground work. 0 waits for configured source timeouts.",
    )
    parser.add_argument("--source-balanced", action="store_true", help="Search each corpus_key inside each SQLite source separately.")
    parser.add_argument(
        "--max-corpus-keys-per-source",
        type=int,
        default=0,
        help="When --source-balanced is set, scan at most this many corpus keys per SQLite source. 0 means all keys.",
    )
    parser.add_argument(
        "--query-timeout",
        type=float,
        default=None,
        help="Per-SQLite-query timeout in seconds. 0 disables the timeout.",
    )
    parser.add_argument(
        "--sqlite-immutable",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Open corpus SQLite indexes with mode=ro&immutable=1. This is useful for large read-only WSL/Docker-mounted indexes.",
    )
    parser.add_argument(
        "--case-timeout-seconds",
        type=float,
        default=0.0,
        help="Stop starting more source/rater work for one case after this many seconds. 0 means no case deadline.",
    )
    parser.add_argument(
        "--pos-filter",
        choices=("auto", "hanlp", "substring", "off"),
        default="auto",
        help=(
            "Candidate term/POS filter. auto uses HanLP when available and falls back to substring; "
            "hanlp requires HanLP; substring only checks term containment; off accepts all corpus candidates."
        ),
    )
    parser.add_argument("--progress", action="store_true", help="Print per-source and per-term lookup progress.")
    parser.add_argument("--definition-affinity-weight", type=float, default=1.0)
    parser.add_argument("--require-affinity-for-multi-sense", action="store_true")
    parser.add_argument("--run-rater", action="store_true", help="Call the contextual Ollama sense rater.")
    parser.add_argument(
        "--rater-provider",
        choices=("ollama", "dry-run"),
        default="ollama",
        help="Contextual rater provider for benchmark runs.",
    )
    parser.add_argument("--max-rated-candidates", type=int, default=5, help="Unique candidates to rate per case.")
    parser.add_argument("--rater-model", default=os.getenv("SENSE_MATCH_LLM_MODEL", "qwen3:14b"))
    parser.add_argument("--ollama-base-url", default=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))
    parser.add_argument("--rater-timeout", type=int, default=int(os.getenv("SENSE_MATCH_TIMEOUT_SECONDS", "120")))
    parser.add_argument("--rater-temperature", type=float, default=DEFAULT_RATER_TEMPERATURE)
    parser.add_argument("--rater-top-p", type=float, default=DEFAULT_RATER_TOP_P)
    parser.add_argument("--rater-top-k", type=int, default=DEFAULT_RATER_TOP_K)
    parser.add_argument("--rater-seed", type=int, default=DEFAULT_RATER_SEED)
    parser.add_argument("--rater-num-predict", type=int, default=DEFAULT_RATER_NUM_PREDICT)
    parser.add_argument("--rater-cache", default=str(DEFAULT_RATER_CACHE), help="JSON cache for benchmark contextual ratings.")
    parser.add_argument("--rater-min-confidence", type=float, default=DEFAULT_RATER_MIN_CONFIDENCE)
    parser.add_argument("--rater-min-sense-score", type=float, default=DEFAULT_RATER_MIN_SENSE_SCORE)
    parser.add_argument("--rater-min-pos-score", type=float, default=DEFAULT_RATER_MIN_POS_SCORE)
    parser.add_argument("--rater-min-usefulness-score", type=float, default=DEFAULT_RATER_MIN_USEFULNESS_SCORE)
    parser.add_argument(
        "--rater-thinking",
        action="store_true",
        help="Allow Qwen3 thinking mode. By default the benchmark requests /no_think for deterministic JSON rating.",
    )
    parser.add_argument(
        "--run-fallback",
        action="store_true",
        help="Generate and judge LLM fallback examples for unresolved strict split senses.",
    )
    parser.add_argument(
        "--fallback-provider",
        choices=("ollama", "dry-run"),
        default="ollama",
        help="Fallback example provider for benchmark runs.",
    )
    parser.add_argument(
        "--fallback-model",
        default=os.getenv("SENSE_FALLBACK_OLLAMA_MODEL", DEFAULT_SENSE_FALLBACK_MODEL),
        help="Base Ollama model for fallback generation/judging.",
    )
    parser.add_argument(
        "--fallback-generation-model",
        default=os.getenv("SENSE_FALLBACK_EXAMPLE_GENERATION_MODEL", ""),
        help="Optional model override for generated fallback examples.",
    )
    parser.add_argument(
        "--fallback-judge-model",
        default=os.getenv("SENSE_FALLBACK_EXAMPLE_JUDGE_MODEL", ""),
        help="Optional model override for judging generated fallback examples.",
    )
    parser.add_argument(
        "--fallback-base-url",
        default=os.getenv("SENSE_FALLBACK_OLLAMA_BASE_URL", ""),
        help="Ollama base URL for fallback generation. Defaults to --ollama-base-url.",
    )
    parser.add_argument(
        "--fallback-timeout",
        type=int,
        default=int(os.getenv("SENSE_FALLBACK_TIMEOUT_SECONDS", str(DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS))),
        help="Per fallback generation/judge request timeout in seconds.",
    )
    parser.add_argument(
        "--fallback-candidate-count",
        type=int,
        default=DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT,
        help="Generated examples requested per unresolved sense.",
    )
    parser.add_argument(
        "--fallback-cache",
        default=str(WORKSPACE_ROOT / "runtime" / "sense_split_benchmark_fallback_cache.json"),
        help="JSON cache for benchmark fallback generation and judgement.",
    )
    parser.add_argument("--fallback-temperature", type=float, default=DEFAULT_SENSE_FALLBACK_TEMPERATURE)
    parser.add_argument("--fallback-top-p", type=float, default=DEFAULT_SENSE_FALLBACK_TOP_P)
    parser.add_argument("--fallback-top-k", type=int, default=DEFAULT_SENSE_FALLBACK_TOP_K)
    parser.add_argument("--fallback-seed", type=int, default=DEFAULT_SENSE_FALLBACK_SEED)
    parser.add_argument("--fallback-num-ctx", type=int, default=DEFAULT_SENSE_FALLBACK_NUM_CTX)
    parser.add_argument("--fallback-num-predict", type=int, default=DEFAULT_SENSE_FALLBACK_NUM_PREDICT)
    parser.add_argument(
        "--fallback-thinking",
        action="store_true",
        help="Allow thinking mode for fallback generation/judgement. Defaults to /no_think for Qwen3.",
    )
    raw_argv = sys.argv[1:]
    args = parser.parse_args()
    apply_preset_args(args, raw_argv)
    apply_acceptance_profile_args(args, raw_argv)
    if args.repeat < 1:
        parser.error("--repeat must be >= 1")
    if args.min_duration_seconds < 0:
        parser.error("--min-duration-seconds must be >= 0")
    if args.max_duration_seconds < 0:
        parser.error("--max-duration-seconds must be >= 0")
    if args.max_duration_seconds and args.max_duration_seconds < args.min_duration_seconds:
        parser.error("--max-duration-seconds must be >= --min-duration-seconds")
    if args.kaikki_max_definitions < 1:
        parser.error("--kaikki-max-definitions must be >= 1")
    if args.candidate_limit < 1:
        parser.error("--candidate-limit must be >= 1")
    if args.max_results_per_source < 1:
        parser.error("--max-results-per-source must be >= 1")
    if args.max_false_active < 0:
        parser.error("--max-false-active must be >= 0")
    if args.max_suspended_unresolved_rate < 0 or args.max_suspended_unresolved_rate > 1:
        parser.error("--max-suspended-unresolved-rate must be between 0 and 1")
    if args.max_query_timeout_reports < -1:
        parser.error("--max-query-timeout-reports must be >= -1")
    if args.min_active_labeled_accuracy < 0 or args.min_active_labeled_accuracy > 1:
        parser.error("--min-active-labeled-accuracy must be between 0 and 1")
    if args.max_drop_candidates_without_approval < 0:
        parser.error("--max-drop-candidates-without-approval must be >= 0")
    if args.max_drop_decision_rate < 0 or args.max_drop_decision_rate > 1:
        parser.error("--max-drop-decision-rate must be between 0 and 1")
    if args.max_case_timeouts < -1:
        parser.error("--max-case-timeouts must be >= -1")
    if args.max_fallback_error_count < -1:
        parser.error("--max-fallback-error-count must be >= -1")
    if args.min_split_family_created_rate < 0 or args.min_split_family_created_rate > 1:
        parser.error("--min-split-family-created-rate must be between 0 and 1")
    if args.min_fallback_selected_rate < 0 or args.min_fallback_selected_rate > 1:
        parser.error("--min-fallback-selected-rate must be between 0 and 1")
    if args.background_workers < 1:
        parser.error("--background-workers must be >= 1")
    if args.background_wait_seconds < 0:
        parser.error("--background-wait-seconds must be >= 0")
    if args.opus_showmax < 1:
        parser.error("--opus-showmax must be >= 1")
    if args.opus_delay < 0:
        parser.error("--opus-delay must be >= 0")
    if args.opus_timeout <= 0:
        parser.error("--opus-timeout must be > 0")
    if args.opus_max_english_queries < 1:
        parser.error("--opus-max-english-queries must be >= 1")
    if args.opus_max_candidates < 1:
        parser.error("--opus-max-candidates must be >= 1")
    if args.max_corpus_keys_per_source < 0:
        parser.error("--max-corpus-keys-per-source must be >= 0")
    if args.query_timeout is not None and args.query_timeout < 0:
        parser.error("--query-timeout must be >= 0")
    if args.case_timeout_seconds < 0:
        parser.error("--case-timeout-seconds must be >= 0")
    if args.max_rated_candidates < 0:
        parser.error("--max-rated-candidates must be >= 0")
    if args.rater_top_k < 1:
        parser.error("--rater-top-k must be >= 1")
    if args.rater_num_predict < 1:
        parser.error("--rater-num-predict must be >= 1")
    for flag, value in (
        ("--rater-min-confidence", args.rater_min_confidence),
        ("--rater-min-sense-score", args.rater_min_sense_score),
        ("--rater-min-pos-score", args.rater_min_pos_score),
        ("--rater-min-usefulness-score", args.rater_min_usefulness_score),
    ):
        if value < 0 or value > 1:
            parser.error(f"{flag} must be between 0 and 1")
    if args.fallback_timeout < 1:
        parser.error("--fallback-timeout must be >= 1")
    if args.fallback_candidate_count < 1:
        parser.error("--fallback-candidate-count must be >= 1")
    if args.fallback_top_k < 1:
        parser.error("--fallback-top-k must be >= 1")
    if args.fallback_num_ctx < 1:
        parser.error("--fallback-num-ctx must be >= 1")
    if args.fallback_num_predict < 1:
        parser.error("--fallback-num-predict must be >= 1")
    return args


def apply_preset_args(args: argparse.Namespace, raw_argv: list[str]) -> None:
    """Apply benchmark presets without overriding explicitly supplied flags."""

    if not args.preset:
        return
    explicit = explicit_cli_flags(raw_argv)

    def set_if_missing(flag: str, name: str, value: Any) -> None:
        if flag not in explicit:
            setattr(args, name, value)

    if args.preset == "fast-local":
        set_if_missing("--sources", "sources", "general,literary,zhwiki")
        set_if_missing("--case-timeout-seconds", "case_timeout_seconds", 30.0)
        set_if_missing("--source-scheduling", "source_scheduling", "sequential")
    elif args.preset == "local-rater":
        set_if_missing("--sources", "sources", "general,literary,zhwiki,mnbvc")
        if "--run-rater" not in explicit:
            args.run_rater = True
        set_if_missing("--max-rated-candidates", "max_rated_candidates", 3)
        set_if_missing("--case-timeout-seconds", "case_timeout_seconds", 60.0)
    elif args.preset == "local-fallback":
        set_if_missing("--sources", "sources", "general,literary,zhwiki,mnbvc")
        if "--run-rater" not in explicit:
            args.run_rater = True
        if "--run-fallback" not in explicit:
            args.run_fallback = True
        set_if_missing("--max-rated-candidates", "max_rated_candidates", 3)
        set_if_missing("--case-timeout-seconds", "case_timeout_seconds", 75.0)
    elif args.preset == "background-audit":
        set_if_missing("--sources", "sources", "general,literary,zhwiki,mnbvc,opus-local,wmt,opus")
        if "--run-rater" not in explicit:
            args.run_rater = True
        if "--run-fallback" not in explicit:
            args.run_fallback = True
        set_if_missing("--source-scheduling", "source_scheduling", "background")
        set_if_missing("--background-wait-seconds", "background_wait_seconds", 45.0)
        set_if_missing("--case-timeout-seconds", "case_timeout_seconds", 90.0)
        set_if_missing("--max-rated-candidates", "max_rated_candidates", 5)
    elif args.preset == "pressure-90":
        set_if_missing("--sources", "sources", "zhwiki,mnbvc,opus-local,wmt,opus")
        if "--run-rater" not in explicit:
            args.run_rater = True
        if "--run-fallback" not in explicit:
            args.run_fallback = True
        set_if_missing("--source-scheduling", "source_scheduling", "background")
        set_if_missing("--background-wait-seconds", "background_wait_seconds", 60.0)
        set_if_missing("--case-timeout-seconds", "case_timeout_seconds", 90.0)
        set_if_missing("--min-duration-seconds", "min_duration_seconds", 60.0)
        set_if_missing("--max-duration-seconds", "max_duration_seconds", 90.0)


def apply_acceptance_profile_args(args: argparse.Namespace, raw_argv: list[str]) -> None:
    """Apply named acceptance-gate defaults without overriding explicit thresholds."""

    explicit = explicit_cli_flags(raw_argv)

    def set_if_missing(flag: str, name: str, value: Any) -> None:
        if flag not in explicit:
            setattr(args, name, value)

    if args.acceptance_profile == "exploratory":
        return
    if args.acceptance_profile == "regression":
        set_if_missing("--max-false-active", "max_false_active", 0)
        set_if_missing("--max-query-timeout-reports", "max_query_timeout_reports", 0)
        set_if_missing("--max-case-timeouts", "max_case_timeouts", 0)
        set_if_missing("--max-drop-candidates-without-approval", "max_drop_candidates_without_approval", 0)
        set_if_missing("--max-drop-decision-rate", "max_drop_decision_rate", 0.0)
        set_if_missing("--max-fallback-error-count", "max_fallback_error_count", 0)
        set_if_missing("--min-split-family-created-rate", "min_split_family_created_rate", 1.0)
    elif args.acceptance_profile == "strict":
        set_if_missing("--max-false-active", "max_false_active", 0)
        set_if_missing("--max-query-timeout-reports", "max_query_timeout_reports", 0)
        set_if_missing("--max-case-timeouts", "max_case_timeouts", 0)
        set_if_missing("--max-drop-candidates-without-approval", "max_drop_candidates_without_approval", 0)
        set_if_missing("--max-drop-decision-rate", "max_drop_decision_rate", 0.0)
        set_if_missing("--max-fallback-error-count", "max_fallback_error_count", 0)
        set_if_missing("--min-split-family-created-rate", "min_split_family_created_rate", 1.0)
        set_if_missing("--min-active-labeled-accuracy", "min_active_labeled_accuracy", 0.95)
        set_if_missing("--max-suspended-unresolved-rate", "max_suspended_unresolved_rate", 0.25)
        set_if_missing("--min-fallback-selected-rate", "min_fallback_selected_rate", 0.75)


def explicit_cli_flags(raw_argv: list[str]) -> set[str]:
    """Return explicitly supplied long options, normalizing --flag=value."""

    return {flag.split("=", 1)[0] for flag in raw_argv if flag.startswith("--")}


def load_cases(path: Path, *, allow_missing_definitions: bool = False) -> list[BenchmarkCase]:
    if not path.exists():
        raise FileNotFoundError(
            f"{path} does not exist. Start with --input {DEFAULT_INPUT} or create a JSONL gold file."
        )
    if path.suffix.casefold() == ".jsonl":
        rows = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    else:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(payload, dict):
            rows = list(payload.get("cases") or [])
        elif isinstance(payload, list):
            rows = payload
        else:
            raise ValueError("JSON input must be an array or an object with a cases key")
    return [
        case_from_payload(row, index=index, allow_missing_definitions=allow_missing_definitions)
        for index, row in enumerate(rows, start=1)
    ]


def case_from_payload(
    payload: dict[str, Any],
    *,
    index: int,
    allow_missing_definitions: bool = False,
) -> BenchmarkCase:
    term = str(payload.get("term") or payload.get("traditional") or "").strip()
    if not term:
        raise ValueError(f"case {index} is missing term")
    traditional = str(payload.get("traditional") or term).strip()
    simplified = str(payload.get("simplified") or "").strip()
    definitions = definitions_from_payload(payload)
    if not definitions and not allow_missing_definitions:
        raise ValueError(f"case {index} is missing definitions")
    labels = tuple(label_from_payload(item) for item in payload.get("labels") or payload.get("expected_matches") or [])
    expected_count = payload.get("expected_sense_count")
    return BenchmarkCase(
        case_id=str(payload.get("id") or payload.get("case_id") or f"case-{index}"),
        term=term,
        traditional=traditional,
        simplified=simplified,
        pos=str(payload.get("pos") or "").strip(),
        pinyin=str(payload.get("pinyin") or "").strip(),
        definitions=definitions,
        expected_sense_count=int(expected_count) if expected_count is not None else None,
        search_cues=search_cues_from_payload(payload),
        labels=labels,
    )


def definitions_from_payload(payload: dict[str, Any]) -> tuple[str, ...]:
    raw = payload.get("definitions")
    if raw is None:
        raw = payload.get("definition")
    if raw is None:
        raw = payload.get("senses")
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, list):
        values = []
        for item in raw:
            if isinstance(item, dict):
                text = str(item.get("definition") or item.get("gloss") or "").strip()
            else:
                text = str(item).strip()
            if text:
                values.append(text)
        return tuple(values)
    return ()


def search_cues_from_payload(payload: dict[str, Any]) -> tuple[str, ...]:
    raw = payload.get("search_cues") or payload.get("cues") or ()
    values: list[str] = []
    if isinstance(raw, str):
        parts = re.split(r";|\n", raw)
    elif isinstance(raw, list):
        parts = raw
    else:
        parts = ()
    for part in parts:
        cue = str(part).strip()
        if cue:
            values.append(cue)
    return tuple(dict.fromkeys(values))


def label_from_payload(payload: dict[str, Any]) -> ExampleLabel:
    zh = str(payload.get("zh") or payload.get("sentence") or payload.get("text") or "").strip()
    if not zh:
        raise ValueError("label is missing zh/sentence/text")
    sense_index = int(payload.get("sense_index") or payload.get("best_sense_index") or 0)
    if sense_index < 1:
        raise ValueError("label sense_index must be >= 1")
    return ExampleLabel(
        zh=zh,
        sense_index=sense_index,
        decision=str(payload.get("decision") or "accept").strip().casefold(),
    )


def apply_kaikki_definitions(
    cases: list[BenchmarkCase],
    args: argparse.Namespace,
    kaikki_source: ChineseKaikkiSource,
) -> list[BenchmarkCase]:
    """Return cases with definitions fetched from Kaikki according to CLI mode."""

    resolved_cases: list[BenchmarkCase] = []
    for case in cases:
        if case.definitions and args.kaikki_definitions == "missing":
            resolved_cases.append(case)
            continue

        started = time.perf_counter()
        try:
            entry_rows, matched_term = resolve_entries(case.term, kaikki_source)
            definitions, pronunciation = select_kaikki_definitions(
                case,
                entry_rows,
                matched_term,
                max_definitions=args.kaikki_max_definitions,
            )
            status = "ok" if definitions else "no_definitions"
        except Exception as exc:
            entry_rows = []
            matched_term = ""
            definitions = ()
            pronunciation = ""
            status = f"error:{exc}"
        elapsed = time.perf_counter() - started

        if definitions:
            resolved = replace(
                case,
                definitions=definitions,
                pinyin=case.pinyin or pronunciation,
                definition_source="kaikki",
                definition_matched_term=matched_term,
                definition_lookup_seconds=round(elapsed, 6),
            )
        elif case.definitions:
            resolved = replace(
                case,
                definition_source=f"{case.definition_source}+kaikki:{status}",
                definition_matched_term=matched_term,
                definition_lookup_seconds=round(elapsed, 6),
            )
        else:
            resolved = replace(
                case,
                definition_source=f"kaikki:{status}",
                definition_matched_term=matched_term,
                definition_lookup_seconds=round(elapsed, 6),
            )

        if args.progress:
            print(
                "  [kaikki] "
                f"case={case.case_id} term={case.term} status={status} "
                f"entries={len(entry_rows)} definitions={len(definitions)} "
                f"matched={matched_term or '(none)'} seconds={round(elapsed, 6)}",
                flush=True,
            )
        resolved_cases.append(resolved)
    return resolved_cases


def select_kaikki_definitions(
    case: BenchmarkCase,
    entry_rows: list[dict],
    matched_term: str,
    *,
    max_definitions: int,
) -> tuple[tuple[str, ...], str]:
    """Return POS-matched Kaikki definitions and pronunciation for a benchmark case."""

    bundles = build_bundles(
        entry_rows,
        case.term,
        case.traditional,
        case.simplified,
        matched_term,
    )
    wanted_pos = dictionary_entries.normalize_pos_key(case.pos)
    selected = None
    if wanted_pos:
        for bundle in bundles:
            bundle_keys = {
                dictionary_entries.normalize_pos_key(bundle.part_of_speech_key),
                dictionary_entries.normalize_pos_key(bundle.part_of_speech_label),
            }
            if wanted_pos in bundle_keys:
                selected = bundle
                break
    if selected is None:
        selected = next((bundle for bundle in bundles if bundle.definitions), None)
    if selected is not None and selected.definitions:
        return tuple(selected.definitions[:max_definitions]), selected.pronunciation

    definitions: list[str] = []
    seen: set[str] = set()
    for entry in dictionary_entries.sort_entries(entry_rows):
        for definition in dictionary_entries.extract_all_definitions(entry):
            key = definition.casefold()
            if key in seen:
                continue
            seen.add(key)
            definitions.append(definition)
            if len(definitions) >= max_definitions:
                break
        if len(definitions) >= max_definitions:
            break
    pronunciation = ""
    for entry in dictionary_entries.sort_entries(entry_rows):
        pronunciation = dictionary_entries.entry_pinyin(entry)
        if pronunciation:
            break
    return tuple(definitions), pronunciation


def configured_sources(
    args: argparse.Namespace,
    http_client: ExternalHttpClient,
) -> tuple[BenchmarkSource, ...]:
    builtin = {
        "general": CorpusSource(
            label="general",
            index_path=Path(args.general_index),
            searcher_cls=IndexedCorpusSearcher,
            latency_class="sync",
            source_type="sqlite_index",
        ),
        "literary": CorpusSource(
            label="literary",
            index_path=Path(args.literary_index),
            searcher_cls=IndexedCorpusSearcher,
            latency_class="sync",
            source_type="sqlite_index",
        ),
        "zhwiki": CorpusSource(
            label="zhwiki",
            index_path=Path(args.zhwiki_index),
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
            latency_class="sync",
            source_type="sqlite_index",
        ),
        "mnbvc": CorpusSource(
            label="mnbvc",
            index_path=Path(args.mnbvc_index),
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
            latency_class="batch_background",
            source_type="local_mnbvc_index",
        ),
        "opus-local": CorpusSource(
            label="opus-local",
            index_path=Path(args.opus_local_index),
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
            latency_class="batch_background",
            source_type="local_opus_index",
        ),
        "wmt": CorpusSource(
            label="wmt",
            index_path=Path(args.wmt_index),
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
            latency_class="batch_background",
            source_type="local_wmt_index",
        ),
        "opus": OpusCwbSource(
            label="opus",
            latency_class="batch_background",
            corpora=tuple(args.opus_corpus or DEFAULT_OPUS_CORPORA),
            cache_dir=Path(args.opus_cache_dir),
            base_url=str(args.opus_base_url or OPUS_CQP_URL),
            showmax=args.opus_showmax,
            delay=args.opus_delay,
            timeout=args.opus_timeout,
            user_agent=str(args.opus_user_agent or "anki-builder-sense-split-benchmark/1.0"),
            include_cue_queries=args.opus_include_cue_queries,
            english_bridge=args.opus_english_bridge,
            english_queries=tuple(str(query).strip() for query in args.opus_english_query if str(query).strip()),
            max_english_queries=args.opus_max_english_queries,
            max_candidates=args.opus_max_candidates,
            http_client=http_client,
        ),
    }
    labels = [label.strip() for label in str(args.sources or "").split(",") if label.strip()]
    sources: list[BenchmarkSource] = []
    for label in labels:
        if label not in builtin:
            raise ValueError(f"unknown built-in source label: {label}")
        sources.append(builtin[label])
    for raw in args.custom_index:
        if "=" not in raw:
            raise ValueError("--custom-index must use LABEL=PATH")
        label, path = raw.split("=", 1)
        sources.append(
            CorpusSource(
                label=label.strip(),
                index_path=Path(path.strip()),
                searcher_cls=IndexedCorpusSearcher,
                latency_class="sync",
                source_type="custom_sqlite_index",
            )
        )
    return tuple(sources)


def create_benchmark_fallback_provider(
    args: argparse.Namespace,
    http_client: ExternalHttpClient,
) -> Any:
    """Return the explicit fallback provider used by this benchmark run."""

    if args.fallback_provider == "dry-run":
        return DryRunSenseFallbackProvider()

    base_url = str(args.fallback_base_url or args.ollama_base_url or "http://localhost:11434").strip()
    base_model = str(args.fallback_model or DEFAULT_SENSE_FALLBACK_MODEL).strip() or DEFAULT_SENSE_FALLBACK_MODEL
    cache_path = Path(args.fallback_cache)
    return create_ollama_sense_fallback_service(
        SenseFallbackConfig(
            enabled=True,
            model=base_model,
            timeout_seconds=args.fallback_timeout,
            cache_path=cache_path,
            cache_version=SCHEMA_VERSION,
            profile_id="benchmark",
            language_pack_id="chinese",
            card_template_id="chinese-vocab-v1",
            provider_id="ollama",
            temperature=args.fallback_temperature,
            top_p=args.fallback_top_p,
            top_k=args.fallback_top_k,
            seed=args.fallback_seed,
            num_ctx=args.fallback_num_ctx,
            num_predict=args.fallback_num_predict,
            thinking=args.fallback_thinking,
            example_generation_model=str(args.fallback_generation_model or base_model).strip() or base_model,
            example_judge_model=str(args.fallback_judge_model or base_model).strip() or base_model,
            example_generation_thinking=args.fallback_thinking,
            example_judge_thinking=args.fallback_thinking,
        ),
        BenchmarkProviderLogger(),
        cache_registry=SenseFallbackCacheRegistry(),
        client=ExternalHttpOllamaClient(base_url, http_client),
    )


def create_benchmark_rater_provider(
    args: argparse.Namespace,
    cases: list[BenchmarkCase],
    http_client: ExternalHttpClient,
) -> Any:
    """Return the explicit contextual rater used by this benchmark run."""

    if args.rater_provider == "dry-run":
        return DryRunContextualSenseRater(cases)
    return OllamaContextualSenseRater(
        ContextualSenseRaterSettings(
            model=args.rater_model,
            timeout_seconds=args.rater_timeout,
            temperature=args.rater_temperature,
            top_p=args.rater_top_p,
            top_k=args.rater_top_k,
            seed=args.rater_seed,
            num_predict=args.rater_num_predict,
            thinking=args.rater_thinking,
        ),
        ExternalHttpOllamaClient(args.ollama_base_url, http_client),
    )


class DryRunContextualSenseRater:
    """Deterministic benchmark rater driven by gold labels and simple defaults."""

    def __init__(self, cases: list[BenchmarkCase]) -> None:
        self._labels_by_sentence: dict[str, ExampleLabel] = {}
        for case in cases:
            for label in case.labels:
                self._labels_by_sentence.setdefault(normalize_sentence(label.zh), label)

    def rate(
        self,
        *,
        term: str,
        simplified: str,
        pos: str,
        pinyin: str,
        sentence: str,
        source: str,
        senses: tuple[ContextualSense, ...],
        existing_translation: str = "",
    ) -> ContextualSenseRating:
        del term, simplified, pos, pinyin, source, existing_translation
        label = self._labels_by_sentence.get(normalize_sentence(sentence))
        if label is not None and label.decision == "accept":
            return ContextualSenseRating(
                decision="accept",
                confidence=1.0,
                sense_score=1.0,
                pos_score=1.0,
                usefulness_score=1.0,
                contextual_meaning_en="dry-run gold accept",
                matched_sense_indices=(label.sense_index,),
                best_sense_index=label.sense_index,
                reason="dry-run accepted gold label",
            )
        if label is not None:
            return ContextualSenseRating(
                decision="reject",
                confidence=1.0,
                sense_score=0.0,
                pos_score=0.0,
                usefulness_score=0.0,
                contextual_meaning_en="dry-run gold reject",
                matched_sense_indices=(),
                best_sense_index=None,
                reason="dry-run rejected gold label",
            )
        if len(senses) == 1:
            return ContextualSenseRating(
                decision="accept",
                confidence=0.7,
                sense_score=0.7,
                pos_score=0.7,
                usefulness_score=0.7,
                contextual_meaning_en="dry-run single-sense default",
                matched_sense_indices=(senses[0].index,),
                best_sense_index=senses[0].index,
                reason="dry-run accepted unlabeled single-sense candidate",
            )
        return ContextualSenseRating(
            decision="manual_review",
            confidence=0.4,
            sense_score=0.4,
            pos_score=0.4,
            usefulness_score=0.4,
            contextual_meaning_en="dry-run unlabeled multi-sense candidate",
            matched_sense_indices=(),
            best_sense_index=None,
            reason="dry-run requires labels for multi-sense acceptance",
        )


class DryRunSenseFallbackProvider:
    """Deterministic fallback provider for benchmark plumbing validation."""

    def generate_examples(
        self,
        task: LlmExampleTask,
        *,
        candidate_count: int = DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT,
        deadline_monotonic: float | None = None,
    ) -> ExampleGenerationResult:
        del deadline_monotonic
        candidates = tuple(
            LlmGeneratedExampleCandidate(
                zh=dry_run_fallback_sentence(task, index),
                rationale=f"dry-run candidate for sense {task.sense_index}",
                register="idiom" if task.part_of_speech.casefold() == "idiom" else "modern",
            )
            for index in range(1, max(candidate_count, 1) + 1)
        )
        return ExampleGenerationResult(
            status="ok",
            candidates=candidates,
            notes="dry-run fallback generation",
            source=LLM_GENERATED_EXAMPLE_SOURCE,
            flag=LLM_GENERATED_EXAMPLE_FLAG,
            cached=False,
        )

    def judge_examples(
        self,
        task: LlmExampleTask,
        generation: ExampleGenerationResult,
        *,
        deadline_monotonic: float | None = None,
    ) -> ExampleJudgementResult:
        del deadline_monotonic
        judged = tuple(
            LlmJudgedExampleCandidate(
                zh=candidate.zh,
                decision="review_candidate" if index == 0 else "reject",
                sense_match_score=0.9 if index == 0 else 0.4,
                pos_match_score=0.9 if index == 0 else 0.4,
                naturalness_score=0.8 if index == 0 else 0.4,
                study_value_score=0.8 if index == 0 else 0.3,
                ambiguity_score=0.1 if index == 0 else 0.6,
                reason="dry-run selected first candidate" if index == 0 else "dry-run rejected extra candidate",
            )
            for index, candidate in enumerate(generation.candidates)
        )
        return ExampleJudgementResult(
            status="ok",
            row_decision="llm_review_candidate" if judged else "no_good_llm_candidate",
            row_reason="dry-run fallback judgement",
            suggested_search_cues=(task.primary or task.term,),
            candidates=judged,
            source=LLM_GENERATED_EXAMPLE_SOURCE,
            flag=LLM_GENERATED_EXAMPLE_FLAG,
            cached=False,
        )


def dry_run_fallback_sentence(task: LlmExampleTask, index: int) -> str:
    """Return a deterministic Mandarin fallback sentence containing the target form."""

    target = task.primary or task.term
    if task.part_of_speech.casefold() == "idiom":
        return f"\u4ed6{target}\uff0c\u4ee4\u4eba\u5370\u8c61\u6df1\u523b\u3002"
    if index == 1:
        return f"\u6211\u5011\u9700\u8981\u6b63\u78ba\u7406\u89e3{target}\u7684\u7528\u6cd5\u3002"
    return f"\u9019\u500b\u4f8b\u5b50\u5c55\u793a\u4e86{target}\u7684\u610f\u601d\u3002"


def configure_pos_filter(args: argparse.Namespace) -> PosFilterConfig:
    """Resolve the requested POS filter once so HanLP failures are not repeated per candidate."""

    requested = str(args.pos_filter or "auto").casefold()
    if requested == "off":
        return PosFilterConfig(
            requested=requested,
            effective="off",
            hanlp_available=False,
            fallback_on_error=False,
            load_seconds=0.0,
            reason="disabled",
        )
    if requested == "substring":
        return PosFilterConfig(
            requested=requested,
            effective="substring",
            hanlp_available=False,
            fallback_on_error=False,
            load_seconds=0.0,
            reason="substring-only",
        )

    started = time.perf_counter()
    pipeline = get_hanlp()
    elapsed = round(time.perf_counter() - started, 6)
    hanlp_available = pipeline is not None and callable(pipeline)
    if hanlp_available:
        return PosFilterConfig(
            requested=requested,
            effective="hanlp",
            hanlp_available=True,
            fallback_on_error=requested == "auto",
            load_seconds=elapsed,
        )

    reason = "HanLP unavailable"
    if pipeline is not None and not callable(pipeline):
        reason = f"HanLP object is not callable: {type(pipeline).__name__}"
    if requested == "hanlp":
        raise SystemExit(f"--pos-filter hanlp requested but {reason}.")
    return PosFilterConfig(
        requested=requested,
        effective="substring",
        hanlp_available=False,
        fallback_on_error=False,
        load_seconds=elapsed,
        reason=reason,
    )


def run_case(
    case: BenchmarkCase,
    sources: tuple[BenchmarkSource, ...],
    args: argparse.Namespace,
    rater: Any | None,
    fallback_provider: Any | None,
    pos_filter: PosFilterConfig,
    *,
    repeat_index: int,
    rater_cache: dict[str, dict[str, Any]] | None = None,
    rater_cache_path: Path | None = None,
) -> dict[str, Any]:
    timings: list[dict[str, Any]] = []
    case_deadline = deadline_from_now(args.case_timeout_seconds)

    split_started = time.perf_counter()
    senses = split_definition_senses(case.definitions)
    timings.append(timing("split_definitions", split_started, {"sense_count": len(senses)}))

    lookup_started = time.perf_counter()
    candidates, source_reports = collect_candidates(case, sources, args, pos_filter, timings, case_deadline)
    timings.append(timing("lookup_total", lookup_started, {"candidate_count": len(candidates)}))

    choose_started = time.perf_counter()
    source_latency_classes = {source.label: source.latency_class for source in sources}
    choices = choose_examples_for_senses(
        senses,
        candidates,
        show_candidates=args.show_candidates,
        definition_affinity_weight=args.definition_affinity_weight,
        require_affinity_for_multi_sense=args.require_affinity_for_multi_sense,
        candidate_group_order=tuple(source.label for source in sources),
        prefer_candidate_group_order=True,
    )
    decisions = evaluate_sense_decisions(senses, choices)
    timings.append(timing("choose_and_decide", choose_started, {"choice_count": len(choices)}))
    corpus_provider_probe = corpus_provider_probe_payload(
        case,
        sources,
        candidates,
        source_reports,
        source_latency_classes=source_latency_classes,
        candidate_limit=args.provider_probe_candidates,
    )

    rating_reports: list[dict[str, Any]] = []
    if rater is not None and args.max_rated_candidates:
        rating_reports = rate_candidates(
            case,
            senses,
            choices,
            candidates,
            rater,
            args,
            timings,
            case_deadline,
            rater_cache=rater_cache,
            rater_cache_path=rater_cache_path,
        )
    fallback_reports: list[dict[str, Any]] = []
    preliminary_outcomes = write_outcomes_payload(
        case,
        senses,
        choices,
        decisions,
        rating_reports,
        source_latency_classes=source_latency_classes,
        rating_thresholds=rater_thresholds_from_args(args),
    )
    if fallback_provider is not None:
        fallback_reports = generate_fallback_examples(
            case,
            senses,
            preliminary_outcomes,
            fallback_provider,
            args,
            timings,
            case_deadline,
        )
    write_outcomes = write_outcomes_payload(
        case,
        senses,
        choices,
        decisions,
        rating_reports,
        fallback_reports,
        source_latency_classes=source_latency_classes,
        rating_thresholds=rater_thresholds_from_args(args),
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "repeat_index": repeat_index,
        "case_timeout_reached": deadline_exceeded(case_deadline),
        "case": case_payload(case),
        "split": split_payload(case, senses),
        "lookup_terms": lookup_terms_for_case(case),
        "sources": source_reports,
        "candidate_count": len(candidates),
        "top_candidates": [candidate_payload(candidate) for candidate in sorted_candidates(candidates)[: args.show_candidates]],
        "corpus_provider_probe": corpus_provider_probe,
        "choices": choices_payload(choices),
        "decisions": decisions_payload(decisions),
        "ratings": rating_reports,
        "rating_summary": rating_summary_payload(rating_reports),
        "fallbacks": fallback_reports,
        "fallback_summary": fallback_summary_payload(fallback_reports),
        "write_outcomes": write_outcomes,
        "write_outcome_summary": write_outcome_summary_payload(write_outcomes),
        "write_outcome_accuracy": write_outcome_accuracy_payload(case, write_outcomes),
        "accuracy": accuracy_payload(case, senses, rating_reports),
        "timings": timings,
    }


def collect_candidates(
    case: BenchmarkCase,
    sources: tuple[BenchmarkSource, ...],
    args: argparse.Namespace,
    pos_filter: PosFilterConfig,
    timings: list[dict[str, Any]],
    case_deadline: float,
) -> tuple[list[SenseExampleCandidate], list[dict[str, Any]]]:
    lookup_terms = lookup_terms_for_case(case)
    candidates: list[SenseExampleCandidate] = []
    source_reports: list[dict[str, Any]] = []
    seen_zh: set[str] = set()

    if args.source_scheduling == "background":
        return collect_candidates_with_background_sources(
            case,
            sources,
            args,
            pos_filter,
            timings,
            case_deadline,
            lookup_terms,
        )

    for source in sources:
        source_started = time.perf_counter()
        report, accepted = collect_one_source_candidates(
            case,
            source,
            args,
            pos_filter,
            lookup_terms,
            seen_zh,
            case_deadline,
            background=False,
        )
        candidates.extend(accepted)
        record_source_result(report, source, source_started, source_reports, timings, args)
        if args.progress:
            print_source_done(report)
        if deadline_exceeded(case_deadline):
            break
    return candidates, source_reports


def collect_candidates_with_background_sources(
    case: BenchmarkCase,
    sources: tuple[BenchmarkSource, ...],
    args: argparse.Namespace,
    pos_filter: PosFilterConfig,
    timings: list[dict[str, Any]],
    case_deadline: float,
    lookup_terms: list[str],
) -> tuple[list[SenseExampleCandidate], list[dict[str, Any]]]:
    """Collect foreground sources while batch sources run concurrently."""

    foreground_sources = tuple(source for source in sources if source.latency_class != "batch_background")
    background_sources = tuple(source for source in sources if source.latency_class == "batch_background")
    candidates: list[SenseExampleCandidate] = []
    source_reports: list[dict[str, Any]] = []
    seen_zh: set[str] = set()
    background_futures: list[tuple[BenchmarkSource, float, Any]] = []
    executor: ThreadPoolExecutor | None = None

    if background_sources:
        executor = ThreadPoolExecutor(max_workers=min(args.background_workers, len(background_sources)))
        for source in background_sources:
            source_started = time.perf_counter()
            background_futures.append(
                (
                    source,
                    source_started,
                    executor.submit(
                        collect_one_source_candidates,
                        case,
                        source,
                        args,
                        pos_filter,
                        lookup_terms,
                        set(),
                        case_deadline,
                        background=True,
                        started_before_foreground=True,
                    ),
                )
            )

    for source in foreground_sources:
        source_started = time.perf_counter()
        report, accepted = collect_one_source_candidates(
            case,
            source,
            args,
            pos_filter,
            lookup_terms,
            seen_zh,
            case_deadline,
            background=False,
        )
        candidates.extend(accepted)
        record_source_result(report, source, source_started, source_reports, timings, args)
        if args.progress:
            print_source_done(report)
        if deadline_exceeded(case_deadline):
            break

    for source, source_started, future in background_futures:
        wait_timeout = None if args.background_wait_seconds == 0 else args.background_wait_seconds
        try:
            report, accepted = future.result(timeout=wait_timeout)
        except FutureTimeout:
            report = background_timeout_source_report(source, pos_filter, source_started)
            accepted = []
            future.cancel()
        except Exception as exc:
            report = background_error_source_report(source, pos_filter, source_started, exc)
            accepted = []
        report["completed_after_foreground"] = True
        if accepted:
            accepted = merge_background_candidates(report, accepted, seen_zh)
            candidates.extend(accepted)
        record_source_result(report, source, source_started, source_reports, timings, args)
        if args.progress:
            print_source_done(report)
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
    return candidates, source_reports


def collect_one_source_candidates(
    case: BenchmarkCase,
    source: BenchmarkSource,
    args: argparse.Namespace,
    pos_filter: PosFilterConfig,
    lookup_terms: list[str],
    seen_zh: set[str],
    case_deadline: float,
    *,
    background: bool,
    started_before_foreground: bool = False,
) -> tuple[dict[str, Any], list[SenseExampleCandidate]]:
    """Collect candidates from one configured source."""

    source_started = time.perf_counter()
    if isinstance(source, OpusCwbSource):
        report, accepted = collect_opus_cwb_candidates(
            case,
            source,
            pos_filter,
            seen_zh,
            case_deadline,
        )
        attach_source_runtime_metadata(
            report,
            source,
            background=background,
            started_before_foreground=started_before_foreground,
        )
        return report, accepted

    report = sqlite_source_report(source, pos_filter, background=background, started_before_foreground=started_before_foreground)
    accepted_candidates: list[SenseExampleCandidate] = []
    if deadline_exceeded(case_deadline):
        report["skipped"] = True
        report["skip_reason"] = "case_timeout"
        report["seconds"] = round(time.perf_counter() - source_started, 6)
        return report, accepted_candidates
    if args.progress:
        print(f"  [lookup] source={source.label} index={source.index_path}", flush=True)
    if source.index_path.exists():
        try:
            searcher = source.searcher_cls(
                source.index_path,
                CorpusSearchSettings(
                    candidate_limit=max(1, int(args.candidate_limit)),
                    query_timeout_seconds=max(
                        0.0,
                        float(getattr(args, "query_timeout", None) or 0.0),
                    ),
                    parallelism=1,
                    debug=False,
                ),
            )
            for lookup_term in lookup_terms:
                if deadline_exceeded(case_deadline):
                    report["skipped"] = True
                    report["skip_reason"] = "case_timeout"
                    break
                term_report, accepted = collect_source_term_candidates(
                    case,
                    source,
                    searcher,
                    lookup_term,
                    args,
                    pos_filter,
                    seen_zh,
                    case_deadline,
                )
                report["terms"].append(term_report)
                report["scored_candidates"] += term_report["scored_candidates"]
                report["accepted_candidates"] += term_report["accepted_candidates"]
                report["pos_rejected_candidates"] += term_report["pos_rejected_candidates"]
                report["term_missing_candidates"] += term_report["term_missing_candidates"]
                report["duplicate_candidates"] += term_report["duplicate_candidates"]
                report["query_timeouts"] += term_report["query_timeouts"]
                report["pos_filter_errors"] += term_report["pos_filter_errors"]
                report["pos_filter_fallbacks"] += term_report["pos_filter_fallbacks"]
                merge_counter_dict(report["pos_filter_status_counts"], term_report["pos_filter_status_counts"])
                accepted_candidates.extend(accepted)
                if args.progress:
                    print(
                        "  [lookup] "
                        f"source={source.label} term={lookup_term} "
                        f"scored={term_report['scored_candidates']} "
                        f"accepted={term_report['accepted_candidates']} "
                        f"pos_rejected={term_report['pos_rejected_candidates']} "
                        f"term_missing={term_report['term_missing_candidates']} "
                        f"duplicates={term_report['duplicate_candidates']} "
                        f"seconds={term_report['seconds']}",
                        flush=True,
                    )
                if int(report["accepted_candidates"]) >= args.max_results_per_source:
                    break
        except Exception as exc:
            report["error"] = str(exc)
    else:
        report["skipped"] = True
        report["skip_reason"] = "missing_index"
        if args.progress:
            print(f"  [lookup] source={source.label} missing=true", flush=True)
    report["seconds"] = round(time.perf_counter() - source_started, 6)
    return report, accepted_candidates


def sqlite_source_report(
    source: CorpusSource,
    pos_filter: PosFilterConfig,
    *,
    background: bool,
    started_before_foreground: bool,
) -> dict[str, Any]:
    """Return the standard report shell for one SQLite source."""

    report: dict[str, Any] = {
        "source": source.label,
        "source_type": source.source_type,
        "latency_class": source.latency_class,
        "index_path": str(source.index_path),
        "missing": not source.index_path.exists(),
        "skipped": False,
        "skip_reason": "",
        "background": background,
        "started_before_foreground": started_before_foreground,
        "completed_after_foreground": False,
        "post_background_duplicate_candidates": 0,
        "pos_filter": pos_filter.effective,
        "terms": [],
        "scored_candidates": 0,
        "accepted_candidates": 0,
        "pos_rejected_candidates": 0,
        "term_missing_candidates": 0,
        "duplicate_candidates": 0,
        "query_timeouts": 0,
        "pos_filter_status_counts": {},
        "pos_filter_errors": 0,
        "pos_filter_fallbacks": 0,
    }
    return report


def attach_source_runtime_metadata(
    report: dict[str, Any],
    source: BenchmarkSource,
    *,
    background: bool,
    started_before_foreground: bool,
) -> None:
    """Attach scheduler metadata to a provider-specific source report."""

    report.setdefault("source", source.label)
    report["source_type"] = "opus_cwb" if isinstance(source, OpusCwbSource) else source.source_type
    report["latency_class"] = source.latency_class
    report["background"] = background
    report["started_before_foreground"] = started_before_foreground
    report.setdefault("completed_after_foreground", False)
    report.setdefault("post_background_duplicate_candidates", 0)


def merge_background_candidates(
    report: dict[str, Any],
    accepted: list[SenseExampleCandidate],
    seen_zh: set[str],
) -> list[SenseExampleCandidate]:
    """Merge background candidates after foreground de-duplication."""

    merged: list[SenseExampleCandidate] = []
    duplicate_count = 0
    for candidate in accepted:
        if candidate.zh in seen_zh:
            duplicate_count += 1
            continue
        seen_zh.add(candidate.zh)
        merged.append(candidate)
    report["background_local_accepted_candidates"] = report.get("accepted_candidates", len(accepted))
    report["post_background_duplicate_candidates"] = duplicate_count
    report["duplicate_candidates"] = int(report.get("duplicate_candidates") or 0) + duplicate_count
    report["accepted_candidates"] = len(merged)
    return merged


def background_timeout_source_report(
    source: BenchmarkSource,
    pos_filter: PosFilterConfig,
    source_started: float,
) -> dict[str, Any]:
    """Return a skipped source report when background wait budget expires."""

    report = minimal_source_report(source, pos_filter)
    report["skipped"] = True
    report["skip_reason"] = "background_wait_timeout"
    report["background"] = True
    report["started_before_foreground"] = True
    report["seconds"] = round(time.perf_counter() - source_started, 6)
    return report


def background_error_source_report(
    source: BenchmarkSource,
    pos_filter: PosFilterConfig,
    source_started: float,
    exc: Exception,
) -> dict[str, Any]:
    """Return a source report when a background source raises unexpectedly."""

    report = minimal_source_report(source, pos_filter)
    report["error"] = str(exc)
    report["errors"] = 1
    report["background"] = True
    report["started_before_foreground"] = True
    report["seconds"] = round(time.perf_counter() - source_started, 6)
    return report


def minimal_source_report(source: BenchmarkSource, pos_filter: PosFilterConfig) -> dict[str, Any]:
    """Return the common report shape for synthetic source failures."""

    index_path = "" if isinstance(source, OpusCwbSource) else str(source.index_path)
    missing = False if isinstance(source, OpusCwbSource) else not source.index_path.exists()
    return {
        "source": source.label,
        "source_type": "opus_cwb" if isinstance(source, OpusCwbSource) else source.source_type,
        "latency_class": source.latency_class,
        "index_path": index_path,
        "missing": missing,
        "skipped": False,
        "skip_reason": "",
        "background": False,
        "started_before_foreground": False,
        "completed_after_foreground": False,
        "post_background_duplicate_candidates": 0,
        "pos_filter": pos_filter.effective,
        "terms": [],
        "scored_candidates": 0,
        "accepted_candidates": 0,
        "pos_rejected_candidates": 0,
        "term_missing_candidates": 0,
        "duplicate_candidates": 0,
        "query_timeouts": 0,
        "pos_filter_status_counts": {},
        "pos_filter_errors": 0,
        "pos_filter_fallbacks": 0,
    }


def record_source_result(
    report: dict[str, Any],
    source: BenchmarkSource,
    source_started: float,
    source_reports: list[dict[str, Any]],
    timings: list[dict[str, Any]],
    args: argparse.Namespace,
) -> None:
    """Append one source report and matching timing row."""

    del args
    source_reports.append(report)
    timings.append(
        timing(
            f"lookup_source:{source.label}",
            source_started,
            {
                "accepted": report.get("accepted_candidates", 0),
                "skipped": report.get("skipped", False),
                "skip_reason": report.get("skip_reason", ""),
                "latency_class": report.get("latency_class", ""),
                "background": report.get("background", False),
            },
        )
    )


def print_source_done(report: dict[str, Any]) -> None:
    """Print the standard per-source progress line."""

    print(
        "  [lookup] "
        f"source={report.get('source', '')} done accepted={report.get('accepted_candidates', 0)} "
        f"cache_hits={report.get('cache_hits', 0)} "
        f"errors={report.get('errors', 0)} "
        f"seconds={report.get('seconds', 0)}",
        flush=True,
    )


def collect_source_term_candidates(
    case: BenchmarkCase,
    source: CorpusSource,
    searcher: IndexedCorpusSearcher,
    lookup_term: str,
    args: argparse.Namespace,
    pos_filter: PosFilterConfig,
    seen_zh: set[str],
    case_deadline: float,
) -> tuple[dict[str, Any], list[SenseExampleCandidate]]:
    started = time.perf_counter()
    report: dict[str, Any] = {
        "term": lookup_term,
        "skipped": False,
        "skip_reason": "",
        "scored_candidates": 0,
        "accepted_candidates": 0,
        "pos_rejected_candidates": 0,
        "term_missing_candidates": 0,
        "duplicate_candidates": 0,
        "query_timeouts": 0,
        "pos_filter_status_counts": {},
        "pos_filter_errors": 0,
        "pos_filter_fallbacks": 0,
    }
    accepted: list[SenseExampleCandidate] = []
    if deadline_exceeded(case_deadline):
        report["skipped"] = True
        report["skip_reason"] = "case_timeout"
        report["seconds"] = round(time.perf_counter() - started, 6)
        return report, accepted
    try:
        matches, query_timeouts = search_matches(searcher, lookup_term, args)
    except Exception as exc:
        report["error"] = str(exc)
        report["seconds"] = round(time.perf_counter() - started, 6)
        return report, accepted
    report["query_timeouts"] = query_timeouts
    report["scored_candidates"] = len(matches)
    for match in matches:
        if deadline_exceeded(case_deadline):
            report["skipped"] = True
            report["skip_reason"] = "case_timeout"
            break
        zh = str(getattr(match, "zh", "") or "")
        filter_result = candidate_matches_pos(zh, lookup_term, card_pos=case.pos, pos_filter=pos_filter)
        increment_counter_key(report["pos_filter_status_counts"], filter_result.status)
        if filter_result.error:
            report["pos_filter_errors"] += 1
        if filter_result.status.endswith("_fallback"):
            report["pos_filter_fallbacks"] += 1
        if not filter_result.accepted:
            if filter_result.status == "missing_term":
                report["term_missing_candidates"] += 1
            else:
                report["pos_rejected_candidates"] += 1
            continue
        if zh in seen_zh:
            report["duplicate_candidates"] += 1
            continue
        seen_zh.add(zh)
        accepted.append(candidate_from_match(match, lookup_term, source.label))
        report["accepted_candidates"] += 1
        if len(accepted) >= args.max_results_per_source:
            break
    report["seconds"] = round(time.perf_counter() - started, 6)
    return report, accepted


def collect_opus_cwb_candidates(
    case: BenchmarkCase,
    source: OpusCwbSource,
    pos_filter: PosFilterConfig,
    seen_zh: set[str],
    case_deadline: float,
) -> tuple[dict[str, Any], list[SenseExampleCandidate]]:
    """Collect benchmark candidates from cached OPUS CWB search responses."""

    started = time.perf_counter()
    report: dict[str, Any] = {
        "source": source.label,
        "source_type": "opus_cwb",
        "latency_class": source.latency_class,
        "corpora": list(source.corpora),
        "base_url": source.base_url,
        "cache_dir": str(source.cache_dir),
        "missing": False,
        "skipped": False,
        "skip_reason": "",
        "background": False,
        "started_before_foreground": False,
        "completed_after_foreground": False,
        "post_background_duplicate_candidates": 0,
        "pos_filter": pos_filter.effective,
        "terms": [],
        "queries": [],
        "raw_hit_count": 0,
        "scored_candidates": 0,
        "accepted_candidates": 0,
        "pos_rejected_candidates": 0,
        "term_missing_candidates": 0,
        "duplicate_candidates": 0,
        "query_timeouts": 0,
        "cache_hits": 0,
        "cache_misses": 0,
        "errors": 0,
        "pos_filter_status_counts": {},
        "pos_filter_errors": 0,
        "pos_filter_fallbacks": 0,
    }
    accepted: list[SenseExampleCandidate] = []
    if deadline_exceeded(case_deadline):
        report["skipped"] = True
        report["skip_reason"] = "case_timeout"
        report["seconds"] = round(time.perf_counter() - started, 6)
        return report, accepted

    hits: list[OpusHit] = []
    query_terms = opus_query_terms_for_case(case, include_cues=source.include_cue_queries)
    english_queries = opus_english_bridge_queries(case, source) if source.english_bridge else []
    for corpus in source.corpora:
        for query in query_terms:
            query_report, query_hits = run_opus_query(
                source,
                corpus=corpus,
                query=query,
                mode="zh",
                case_deadline=case_deadline,
            )
            report["queries"].append(query_report)
            report["terms"].append(query_report)
            merge_opus_query_report(report, query_report)
            hits.extend(query_hits)
            if query_report.get("skipped"):
                report["skipped"] = True
                report["skip_reason"] = query_report.get("skip_reason", "")
                break
        if report["skipped"]:
            break
        for query in english_queries:
            query_report, query_hits = run_opus_query(
                source,
                corpus=corpus,
                query=query,
                mode="en_bridge",
                case_deadline=case_deadline,
            )
            report["queries"].append(query_report)
            report["terms"].append(query_report)
            merge_opus_query_report(report, query_report)
            hits.extend(query_hits)
            if query_report.get("skipped"):
                report["skipped"] = True
                report["skip_reason"] = query_report.get("skip_reason", "")
                break
        if report["skipped"]:
            break

    report["raw_hit_count"] = len(hits)
    ranked = rank_opus_hits(case, hits)
    report["scored_candidates"] = len(ranked)
    for payload in ranked:
        if deadline_exceeded(case_deadline):
            report["skipped"] = True
            report["skip_reason"] = "case_timeout"
            break
        zh = str(payload.get("zh") or "")
        matched_term = str(payload.get("matched_term") or case.term)
        filter_result = candidate_matches_pos(zh, matched_term, card_pos=case.pos, pos_filter=pos_filter)
        increment_counter_key(report["pos_filter_status_counts"], filter_result.status)
        if filter_result.error:
            report["pos_filter_errors"] += 1
        if filter_result.status.endswith("_fallback"):
            report["pos_filter_fallbacks"] += 1
        if not filter_result.accepted:
            if filter_result.status == "missing_term":
                report["term_missing_candidates"] += 1
            else:
                report["pos_rejected_candidates"] += 1
            continue
        if zh in seen_zh:
            report["duplicate_candidates"] += 1
            continue
        seen_zh.add(zh)
        accepted.append(candidate_from_opus_payload(payload))
        report["accepted_candidates"] += 1
        if len(accepted) >= source.max_candidates:
            break

    report["seconds"] = round(time.perf_counter() - started, 6)
    return report, accepted


def run_opus_query(
    source: OpusCwbSource,
    *,
    corpus: str,
    query: str,
    mode: str,
    case_deadline: float,
) -> tuple[dict[str, Any], list[OpusHit]]:
    """Run one OPUS query and return a query report plus parsed hits."""

    started = time.perf_counter()
    lang = "en" if mode == "en_bridge" else "zh"
    alg = "zh" if mode == "en_bridge" else ""
    report: dict[str, Any] = {
        "term": query,
        "query": query,
        "mode": mode,
        "corpus": corpus,
        "lang": lang,
        "alg": alg,
        "status": "unknown",
        "skipped": False,
        "skip_reason": "",
        "cache_hit": False,
        "parsed_hits": 0,
        "total_hits": 0,
        "seconds": 0.0,
    }
    if deadline_exceeded(case_deadline):
        report["status"] = "skipped"
        report["skipped"] = True
        report["skip_reason"] = "case_timeout"
        report["seconds"] = round(time.perf_counter() - started, 6)
        return report, []
    try:
        html_text, cache_hit = fetch_opus_html(
            source,
            corpus,
            query,
            lang=lang,
            alg=alg,
            deadline_monotonic=case_deadline or None,
        )
        report["cache_hit"] = cache_hit
        hits = (
            parse_opus_aligned_hits(html_text, corpus=corpus, query=query)
            if mode == "en_bridge"
            else parse_opus_hits(html_text, corpus=corpus, query=query)
        )
        report["parsed_hits"] = len(hits)
        report["total_hits"] = hits[0].total_hits if hits else 0
        report["status"] = "hit" if hits else "miss"
        report["seconds"] = round(time.perf_counter() - started, 6)
        return report, hits
    except ExternalCallError as exc:
        report.update(external_call_failure_details(exc))
        report["status"] = (
            "timeout"
            if exc.kind
            in {
                ExternalCallFailureKind.CANCELLED,
                ExternalCallFailureKind.TIMEOUT,
            }
            else "error"
        )
    report["seconds"] = round(time.perf_counter() - started, 6)
    return report, []


def merge_opus_query_report(source_report: dict[str, Any], query_report: dict[str, Any]) -> None:
    """Merge one OPUS query report into source-level counters."""

    if not query_report.get("skipped"):
        source_report["cache_hits"] += int(bool(query_report.get("cache_hit")))
        source_report["cache_misses"] += int(not bool(query_report.get("cache_hit")))
    if query_report.get("status") == "timeout":
        source_report["query_timeouts"] += 1
    if query_report.get("status") == "error":
        source_report["errors"] += 1


def opus_query_terms_for_case(case: BenchmarkCase, *, include_cues: bool) -> list[str]:
    terms = lookup_terms_for_case(case)
    if include_cues:
        terms.extend(cue for cue in case.search_cues if cue)
    return list(dict.fromkeys(term for term in terms if term))


def opus_english_bridge_queries(case: BenchmarkCase, source: OpusCwbSource) -> list[str]:
    queries: list[str] = [normalize_english_query(query) for query in source.english_queries]
    for definition in case.definitions:
        queries.extend(english_bridge_queries_from_definition(definition))
    return [query for query in dict.fromkeys(queries) if query][: source.max_english_queries]


def english_bridge_queries_from_definition(definition: str) -> list[str]:
    text = _PAREN_RE.sub(" ", definition)
    text = text.replace(":", ";")
    queries = []
    for part in _EN_SPLIT_RE.split(text):
        query = normalize_english_query(part)
        if query:
            queries.append(query)
    return list(dict.fromkeys(queries))


def normalize_english_query(text: str) -> str:
    match = _EN_WORD_RE.search(text)
    if not match:
        return ""
    query = match.group(0).lower()
    query = re.sub(r"\bto be\b", "", query)
    query = re.sub(r"\bto\b", "", query)
    query = re.sub(r"\b(?:a|an|the|of|for|as)\b", " ", query)
    query = _SPACE_RE.sub(" ", query).strip(" -'")
    if not query or query in _LOW_VALUE_EN_QUERIES:
        return ""
    if len(query) < 3:
        return ""
    return query


def fetch_opus_html(
    source: OpusCwbSource,
    corpus: str,
    query: str,
    *,
    lang: str,
    alg: str = "",
    deadline_monotonic: float | None,
) -> tuple[str, bool]:
    cache_path = opus_cache_file(
        source.cache_dir,
        source.base_url,
        corpus,
        query,
        source.showmax,
        lang=lang,
        alg=alg,
    )
    if cache_path.exists():
        return cache_path.read_text(encoding="utf-8", errors="replace"), True

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    url = opus_query_url(source, corpus, query, lang=lang, alg=alg)
    response = source.http_client.execute(
        ExternalHttpRequest(
            provider_id="opus-cwb-benchmark",
            operation="corpus_query",
            method="GET",
            url=url,
            timeout_seconds=source.timeout,
            deadline_monotonic=deadline_monotonic,
            accepted_statuses=frozenset({200}),
            headers={"User-Agent": source.user_agent},
        )
    )
    encoding = response.encoding or "utf-8"
    try:
        text = response.decode_text(encoding=encoding, errors="replace")
    except LookupError as exc:
        raise ExternalCallError(
            provider_id="opus-cwb-benchmark",
            operation="corpus_query",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"OPUS CWB returned an unknown character encoding {encoding!r}",
            retryable=False,
        ) from exc
    write_text_atomic(cache_path, text)
    if source.delay > 0:
        delay = source.delay
        if deadline_monotonic is not None:
            delay = min(delay, max(0.0, deadline_monotonic - time.monotonic()))
        if delay > 0:
            time.sleep(delay)
    return text, False


def opus_query_url(source: OpusCwbSource, corpus: str, query: str, *, lang: str, alg: str = "") -> str:
    params_dict = {
        "corpus": corpus,
        "lang": lang,
        "query": query,
        "showmax": str(source.showmax),
        "style": "horizontal",
    }
    if alg:
        params_dict["alg"] = alg
    params = urllib.parse.urlencode(params_dict)
    separator = "&" if "?" in source.base_url else "?"
    return f"{source.base_url}{separator}{params}"


def opus_cache_file(
    cache_dir: Path,
    base_url: str,
    corpus: str,
    query: str,
    showmax: int,
    *,
    lang: str,
    alg: str,
) -> Path:
    key = json.dumps(
        {
            "alg": alg,
            "base_url": base_url,
            "corpus": corpus,
            "lang": lang,
            "query": query,
            "showmax": showmax,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    safe_corpus = re.sub(r"[^A-Za-z0-9_.-]+", "_", corpus)
    safe_lang = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{lang}_{alg}" if alg else lang)
    return cache_dir / safe_corpus / safe_lang / f"{digest}.html"


def parse_opus_hits(html_text: str, *, corpus: str, query: str) -> list[OpusHit]:
    result_match = _OPUS_RESULT_RE.search(html_text)
    if not result_match:
        return []
    result_html = result_match.group("body")
    hits_match = _OPUS_HITS_RE.search(result_html)
    total_hits = int(hits_match.group("hits")) if hits_match else 0
    hits: list[OpusHit] = []
    for row_match in _OPUS_ROW_RE.finditer(result_html):
        ref = clean_html_cell(row_match.group("ref"))
        zh = clean_html_cell(row_match.group("sentence"))
        if zh:
            hits.append(OpusHit(corpus=corpus, query=query, ref=ref, zh=zh, total_hits=total_hits))
    return hits


def parse_opus_aligned_hits(html_text: str, *, corpus: str, query: str) -> list[OpusHit]:
    result_match = _OPUS_RESULT_RE.search(html_text)
    if not result_match:
        return []
    result_html = result_match.group("body")
    hits_match = _OPUS_HITS_RE.search(result_html)
    total_hits = int(hits_match.group("hits")) if hits_match else 0
    hits: list[OpusHit] = []
    for row_match in _OPUS_ALIGNED_ROW_RE.finditer(result_html):
        ref = clean_html_cell(row_match.group("ref"))
        en = clean_html_cell(row_match.group("en"))
        zh = clean_html_cell(row_match.group("zh"))
        if zh:
            hits.append(
                OpusHit(
                    corpus=corpus,
                    query=query,
                    ref=ref,
                    zh=zh,
                    total_hits=total_hits,
                    mode="en_bridge",
                    en=en,
                )
            )
    return hits


def clean_html_cell(raw: str) -> str:
    raw = raw.replace("<b>", "").replace("</b>", "")
    text = html.unescape(_HTML_TAG_RE.sub("", raw))
    return _SPACE_RE.sub(" ", text).strip()


def rank_opus_hits(case: BenchmarkCase, hits: list[OpusHit]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    terms = lookup_terms_for_case(case)

    for hit in hits:
        zh = normalize_chinese_spacing(hit.zh)
        if zh in seen:
            continue
        if _LIST_PREFIX_RE.match(zh):
            continue
        seen.add(zh)
        source = f"opus:{hit.corpus}" if hit.mode == "zh" else f"opus-bridge:{hit.corpus}"
        scored = None
        scored_term = ""
        for term in terms:
            scored = score_chinese_only_example(
                Example(
                    zh=zh,
                    en=hit.en,
                    source=source,
                    ref=hit.ref,
                    metadata={
                        "opus_mode": hit.mode,
                        "opus_query": hit.query,
                        "opus_total_hits": str(hit.total_hits),
                    },
                ),
                term,
            )
            if scored is not None:
                scored_term = term
                break
        if scored is None:
            continue
        cue_matches = [cue for cue in case.search_cues if cue and cue in zh]
        score = scored.score + min(len(cue_matches) * 4.0, 12.0)
        reasons = list(scored.reasons)
        if cue_matches:
            reasons.append("cue match: " + ", ".join(cue_matches[:3]))
        if hit.mode == "en_bridge":
            reasons.append(f"English bridge query: {hit.query}")
        candidates.append(
            {
                "zh": scored.example.zh,
                "en": hit.en,
                "source": source,
                "ref": hit.ref or "",
                "opus_mode": hit.mode,
                "opus_query": hit.query,
                "matched_term": scored_term,
                "score": round(score, 3),
                "base_score": scored.score,
                "cue_matches": cue_matches,
                "reasons": reasons,
            }
        )

    return sorted(
        candidates,
        key=lambda candidate: (
            -float(candidate.get("score", 0)),
            str(candidate.get("zh", "")),
            str(candidate.get("source", "")),
        ),
    )


def normalize_chinese_spacing(text: str) -> str:
    text = _SPACE_RE.sub(" ", text).strip()
    text = text.replace("\u2014 \u2014", "\u2014\u2014")
    text = re.sub(fr"(?<={_CJK_CHAR})\s+(?={_CJK_CHAR})", "", text)
    text = re.sub(fr"\s+([{re.escape(_CJK_CLOSE_PUNCT)}])", r"\1", text)
    text = re.sub(fr"([{re.escape(_CJK_OPEN_PUNCT)}])\s+", r"\1", text)
    text = re.sub(fr"([{re.escape(_CJK_CLOSE_PUNCT)}])\s+(?={_CJK_CHAR})", r"\1", text)
    text = re.sub(fr"(?<={_CJK_CHAR})\s+([{re.escape(_CJK_OPEN_PUNCT)}])", r"\1", text)
    text = re.sub(fr"([{re.escape(_CJK_CLOSE_PUNCT)}])\s+([{re.escape(_CJK_CLOSE_PUNCT)}])", r"\1\2", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    return text


def candidate_from_opus_payload(payload: dict[str, Any]) -> SenseExampleCandidate:
    return SenseExampleCandidate(
        zh=str(payload.get("zh") or ""),
        en=str(payload.get("en") or ""),
        source=str(payload.get("source") or "opus"),
        score=float(payload.get("score") or 0.0),
        scorer_reasons=tuple(str(reason) for reason in payload.get("reasons") or ()),
        ref=str(payload.get("ref") or ""),
        lookup_term=str(payload.get("matched_term") or payload.get("opus_query") or ""),
        corpus_group="opus",
        kind="strict",
        reason="accepted from OPUS probe",
        rank_score=float(payload.get("score") or 0.0),
    )


def candidate_matches_pos(
    sentence: str,
    term: str,
    *,
    card_pos: str,
    pos_filter: PosFilterConfig,
) -> CandidateFilterResult:
    """Return whether a corpus sentence should be kept for this benchmark run."""

    if pos_filter.effective == "off":
        return CandidateFilterResult(True, "off")
    if term not in sentence:
        return CandidateFilterResult(False, "missing_term")
    if pos_filter.effective == "substring":
        return CandidateFilterResult(True, "substring")

    pipeline = get_hanlp()
    if pipeline is None or not callable(pipeline):
        if pos_filter.fallback_on_error:
            return CandidateFilterResult(True, "hanlp_unavailable_fallback")
        return CandidateFilterResult(False, "hanlp_unavailable")
    try:
        result = pipeline([sentence], tasks=["tok", "pos"])
        tagged = list(
            zip(
                result["tok"][0],
                result["pos"][0],
                strict=False,
            )
        )
    except Exception as exc:
        if pos_filter.fallback_on_error:
            return CandidateFilterResult(True, "hanlp_error_fallback", error=str(exc))
        return CandidateFilterResult(False, "hanlp_error", error=str(exc))

    match = find_term_match(tagged, term)
    if match is None:
        return CandidateFilterResult(False, "hanlp_no_term_match")

    expected = card_pos_to_ctb(card_pos or "")
    if expected and match.tag not in expected:
        return CandidateFilterResult(False, "hanlp_pos_mismatch", tag=match.tag, mode=match.mode)
    return CandidateFilterResult(True, "hanlp", tag=match.tag, mode=match.mode)


def search_matches(searcher: IndexedCorpusSearcher, lookup_term: str, args: argparse.Namespace) -> tuple[list[Any], int]:
    if not args.source_balanced:
        matches = searcher.search(
            lookup_term,
            limit=args.candidate_limit,
        )
        return matches, int(bool(getattr(searcher, "last_search_timed_out", False)))
    try:
        corpus_keys = searcher.corpus_keys()
    except Exception:
        corpus_keys = []
    if not corpus_keys:
        matches = searcher.search(
            lookup_term,
            limit=args.candidate_limit,
        )
        return matches, int(bool(getattr(searcher, "last_search_timed_out", False)))
    if args.max_corpus_keys_per_source:
        corpus_keys = corpus_keys[: args.max_corpus_keys_per_source]
    matches: list[Any] = []
    seen: set[tuple[str, str]] = set()
    query_timeouts = 0
    for corpus_key in corpus_keys:
        for match in searcher.search(
            lookup_term,
            limit=args.candidate_limit,
            corpus_keys=[corpus_key],
        ):
            identity = (str(getattr(match, "zh", "")), str(getattr(match, "en", "")))
            if identity in seen:
                continue
            seen.add(identity)
            matches.append(match)
        query_timeouts += int(bool(getattr(searcher, "last_search_timed_out", False)))
    return matches, query_timeouts


def candidate_from_match(match: Any, lookup_term: str, source_label: str) -> SenseExampleCandidate:
    example = getattr(match, "example", None)
    return SenseExampleCandidate(
        zh=str(getattr(match, "zh", "") or ""),
        en=str(getattr(match, "en", "") or ""),
        source=str(getattr(match, "source", "") or source_label),
        score=float(getattr(match, "score", 0.0) or 0.0),
        scorer_reasons=tuple(str(reason) for reason in getattr(match, "reasons", ()) or ()),
        ref=str(getattr(example, "ref", "") or ""),
        lookup_term=lookup_term,
        corpus_group=source_label,
        kind="strict",
        reason=f"accepted by POS filter from {source_label}",
        rank_score=float(getattr(match, "score", 0.0) or 0.0),
    )


def rate_candidates(
    case: BenchmarkCase,
    senses: tuple[DefinitionSense, ...],
    choices: tuple[Any, ...],
    candidates: list[SenseExampleCandidate],
    rater: Any,
    args: argparse.Namespace,
    timings: list[dict[str, Any]],
    case_deadline: float,
    *,
    rater_cache: dict[str, dict[str, Any]] | None = None,
    rater_cache_path: Path | None = None,
) -> list[dict[str, Any]]:
    contextual_senses = tuple(ContextualSense(index=sense.sense_index, definition=sense.definition) for sense in senses)
    reports: list[dict[str, Any]] = []
    rater_options = rater_cache_options_from_args(args)
    pool = rating_candidate_pool(choices, candidates, limit=int(getattr(args, "max_rated_candidates", 0) or 0))
    for index, candidate in enumerate(pool, start=1):
        if deadline_exceeded(case_deadline):
            timings.append(
                {
                    "stage": "contextual_rater_skipped",
                    "seconds": 0.0,
                    "metadata": {"candidate_index": index, "status": "case_timeout"},
                }
            )
            break
        started = time.perf_counter()
        cache_key = rater_cache_key(args, case, contextual_senses, candidate, rater_options=rater_options)
        cached = False
        cached_rating = rater_cache.get(cache_key) if rater_cache is not None else None
        if cached_rating is not None:
            rating_payload_value = cached_rating
            status = "cached"
            cached = True
        else:
            try:
                rating = rater.rate(
                    term=case.traditional or case.term,
                    simplified=case.simplified,
                    pos=case.pos,
                    pinyin=case.pinyin,
                    sentence=str(getattr(candidate, "zh", "") or ""),
                    source=str(getattr(candidate, "source", "") or ""),
                    senses=contextual_senses,
                    existing_translation=str(getattr(candidate, "en", "") or ""),
                )
                rating_payload_value = contextual_rating_payload(rating)
                status = "ok"
                if rater_cache is not None:
                    rater_cache[cache_key] = rating_payload_value
                    if rater_cache_path is not None:
                        save_rater_cache(rater_cache_path, rater_cache)
            except Exception as exc:
                rating_payload_value = {"decision": "error", "reason": str(exc)}
                status = "error"
        elapsed = time.perf_counter() - started
        timings.append(
            {
                "stage": "contextual_rater",
                "seconds": round(elapsed, 6),
                "metadata": {
                    "candidate_index": index,
                    "source": str(getattr(candidate, "corpus_group", "") or ""),
                    "status": status,
                    "cached": cached,
                },
            }
        )
        reports.append(
            {
                "candidate_index": index,
                "candidate": candidate_payload(candidate),
                "rating": rating_payload_value,
                "seconds": round(elapsed, 6),
                "cached": cached,
                "cache_key": cache_key,
                "accuracy": rating_accuracy_for_candidate(str(getattr(candidate, "zh", "") or ""), rating_payload_value, case.labels),
            }
        )
    return reports


def rating_candidate_pool(
    choices: tuple[Any, ...],
    candidates: list[SenseExampleCandidate],
    *,
    limit: int,
) -> list[SenseExampleCandidate]:
    """Return deduped contextual rating candidates, prioritizing selected sense evidence."""

    if limit <= 0:
        return []
    selected: list[SenseExampleCandidate] = []
    seen: set[tuple[str, str, str]] = set()

    def add(candidate: Any) -> None:
        if candidate is None:
            return
        identity = rating_candidate_identity(candidate)
        if not identity[0] or identity in seen:
            return
        seen.add(identity)
        selected.append(candidate)

    for choice in choices:
        add(getattr(choice, "chosen", None))
        for candidate in getattr(choice, "candidates", ()) or ():
            add(candidate)
    for candidate in sorted_candidates(candidates):
        add(candidate)
    return selected[:limit]


def rating_candidate_identity(candidate: Any) -> tuple[str, str, str]:
    """Return the benchmark-local candidate identity used for dedupe and cache inputs."""

    return (
        normalize_sentence(str(getattr(candidate, "zh", "") or "")),
        normalize_sentence(str(getattr(candidate, "en", "") or "")),
        str(getattr(candidate, "source", "") or "").strip().casefold(),
    )


def rater_cache_key(
    args: argparse.Namespace,
    case: BenchmarkCase,
    senses: tuple[ContextualSense, ...],
    candidate: Any,
    *,
    rater_options: dict[str, Any],
) -> str:
    """Return a stable cache key for one benchmark contextual rating request."""

    payload = {
        "schema": SCHEMA_VERSION,
        "provider": str(getattr(args, "rater_provider", "") or ""),
        "model": str(getattr(args, "rater_model", "") or ""),
        "rater_options": rater_options,
        "target": {
            "term": case.traditional or case.term,
            "simplified": case.simplified,
            "pos": case.pos,
            "pinyin": case.pinyin,
        },
        "candidate": {
            "sentence": str(getattr(candidate, "zh", "") or ""),
            "existing_translation": str(getattr(candidate, "en", "") or ""),
            "source": str(getattr(candidate, "source", "") or ""),
        },
        "senses": [asdict(sense) for sense in senses],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def rater_cache_options_from_args(args: argparse.Namespace) -> dict[str, Any]:
    """Return contextual rater settings that can affect model output."""

    return {
        "temperature": getattr(args, "rater_temperature", DEFAULT_RATER_TEMPERATURE),
        "top_p": getattr(args, "rater_top_p", DEFAULT_RATER_TOP_P),
        "top_k": getattr(args, "rater_top_k", DEFAULT_RATER_TOP_K),
        "seed": getattr(args, "rater_seed", DEFAULT_RATER_SEED),
        "num_predict": getattr(args, "rater_num_predict", DEFAULT_RATER_NUM_PREDICT),
        "thinking": getattr(args, "rater_thinking", False),
    }


def load_rater_cache(path: Path) -> dict[str, dict[str, Any]]:
    """Load benchmark contextual rating cache, ignoring absent or corrupt files."""

    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_rater_cache(path: Path, cache: dict[str, dict[str, Any]]) -> None:
    """Write benchmark contextual rating cache."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def generate_fallback_examples(
    case: BenchmarkCase,
    senses: tuple[DefinitionSense, ...],
    preliminary_outcomes: list[dict[str, Any]],
    fallback_provider: Any,
    args: argparse.Namespace,
    timings: list[dict[str, Any]],
    case_deadline: float,
) -> list[dict[str, Any]]:
    """Generate and judge LLM fallback examples for unresolved strict senses."""

    senses_by_index = {sense.sense_index: sense for sense in senses}
    reports: list[dict[str, Any]] = []
    for outcome in preliminary_outcomes:
        if outcome.get("active") or not outcome.get("queue_required"):
            continue
        if deadline_exceeded(case_deadline):
            timings.append(
                {
                    "stage": "llm_fallback_skipped",
                    "seconds": 0.0,
                    "metadata": {"sense_index": outcome.get("sense_index"), "status": "case_timeout"},
                }
            )
            break
        sense = senses_by_index.get(int(outcome.get("sense_index") or 0))
        if sense is None:
            continue
        task = fallback_task_for_outcome(case, sense, senses, outcome)
        started = time.perf_counter()
        generation = fallback_provider.generate_examples(
            task,
            candidate_count=args.fallback_candidate_count,
            deadline_monotonic=case_deadline or None,
        )
        judgement = None
        if generation.status == "ok" and generation.candidates and not deadline_exceeded(case_deadline):
            judgement = fallback_provider.judge_examples(task, generation, deadline_monotonic=case_deadline or None)
        elapsed = time.perf_counter() - started
        selected = None
        if judgement is not None and judgement.status == "ok" and judgement.review_candidates:
            selected = judgement.review_candidates[0]
        generation_payload = fallback_generation_payload(generation)
        judgement_payload = fallback_judgement_payload(judgement)
        report = {
            "sense_index": sense.sense_index,
            "definition": sense.definition,
            "seconds": round(elapsed, 6),
            "task": {
                "term": task.term,
                "primary": task.primary,
                "secondary": task.secondary,
                "part_of_speech": task.part_of_speech,
                "sense_index": task.sense_index,
                "definition": task.definition,
                "rejected_example": task.rejected_example,
                "rejected_example_source": task.rejected_example_source,
            },
            "generation": generation_payload,
            "judgement": judgement_payload,
            "selected_candidate": fallback_selected_candidate_payload(selected),
        }
        reports.append(report)
        timings.append(
            {
                "stage": "llm_fallback",
                "seconds": round(elapsed, 6),
                "metadata": {
                    "sense_index": sense.sense_index,
                    "generation_status": generation_payload.get("status"),
                    "row_decision": judgement_payload.get("row_decision"),
                    "selected": selected is not None,
                },
            }
        )
    return reports


def fallback_task_for_outcome(
    case: BenchmarkCase,
    sense: DefinitionSense,
    senses: tuple[DefinitionSense, ...],
    outcome: dict[str, Any],
) -> LlmExampleTask:
    """Return the fallback task for one unresolved strict sibling."""

    rejected = outcome.get("candidate") or {}
    return LlmExampleTask(
        term=case.term,
        primary=case.traditional or case.term,
        secondary=case.simplified,
        part_of_speech=case.pos,
        sense_index=sense.sense_index,
        definition=sense.definition,
        pronunciation=case.pinyin,
        sibling_senses=tuple(
            LlmFallbackSense(sibling.sense_index, sibling.definition)
            for sibling in senses
            if sibling.sense_index != sense.sense_index
        ),
        rejected_example=str(rejected.get("zh") or ""),
        rejected_example_source=str(rejected.get("source") or ""),
        notes=(
            "Benchmark fallback for strict split write outcome. "
            "Generate only if no safe active corpus example exists."
        ),
    )


def fallback_generation_payload(generation: Any) -> dict[str, Any]:
    return {
        "status": str(getattr(generation, "status", "") or ""),
        "candidate_count": len(getattr(generation, "candidates", ()) or ()),
        "candidates": [
            {
                "zh": candidate.zh,
                "rationale": candidate.rationale,
                "register": candidate.register,
            }
            for candidate in getattr(generation, "candidates", ()) or ()
        ],
        "notes": str(getattr(generation, "notes", "") or ""),
        "source": str(getattr(generation, "source", "") or ""),
        "flag": str(getattr(generation, "flag", "") or ""),
        "cache_key": str(getattr(generation, "cache_key", "") or ""),
        "cached": bool(getattr(generation, "cached", False)),
        "error_type": str(getattr(generation, "error_type", "") or ""),
        "error": str(getattr(generation, "error", "") or ""),
    }


def fallback_judgement_payload(judgement: Any | None) -> dict[str, Any]:
    if judgement is None:
        return {
            "status": "not_run",
            "row_decision": "",
            "row_reason": "",
            "review_candidate_count": 0,
            "selected": False,
            "candidates": [],
        }
    return {
        "status": str(getattr(judgement, "status", "") or ""),
        "row_decision": str(getattr(judgement, "row_decision", "") or ""),
        "row_reason": str(getattr(judgement, "row_reason", "") or ""),
        "suggested_search_cues": list(getattr(judgement, "suggested_search_cues", ()) or ()),
        "review_candidate_count": len(getattr(judgement, "review_candidates", ()) or ()),
        "selected": bool(getattr(judgement, "review_candidates", ()) or ()),
        "source": str(getattr(judgement, "source", "") or ""),
        "flag": str(getattr(judgement, "flag", "") or ""),
        "cache_key": str(getattr(judgement, "cache_key", "") or ""),
        "cached": bool(getattr(judgement, "cached", False)),
        "error_type": str(getattr(judgement, "error_type", "") or ""),
        "error": str(getattr(judgement, "error", "") or ""),
        "candidates": [
            {
                "zh": candidate.zh,
                "decision": candidate.decision,
                "sense_match_score": candidate.sense_match_score,
                "pos_match_score": candidate.pos_match_score,
                "naturalness_score": candidate.naturalness_score,
                "study_value_score": candidate.study_value_score,
                "ambiguity_score": candidate.ambiguity_score,
                "reason": candidate.reason,
            }
            for candidate in getattr(judgement, "candidates", ()) or ()
        ],
    }


def fallback_selected_candidate_payload(candidate: Any | None) -> dict[str, Any] | None:
    if candidate is None:
        return None
    return {
        "zh": candidate.zh,
        "source": LLM_GENERATED_EXAMPLE_SOURCE,
        "flag": LLM_GENERATED_EXAMPLE_FLAG,
        "decision": candidate.decision,
        "sense_match_score": candidate.sense_match_score,
        "pos_match_score": candidate.pos_match_score,
        "naturalness_score": candidate.naturalness_score,
        "study_value_score": candidate.study_value_score,
        "ambiguity_score": candidate.ambiguity_score,
        "reason": candidate.reason,
    }


def fallback_summary_payload(fallbacks: list[dict[str, Any]]) -> dict[str, Any]:
    """Return per-case LLM fallback attempt counts."""

    generation_counts = Counter(str((item.get("generation") or {}).get("status") or "unknown") for item in fallbacks)
    row_decisions = Counter(str((item.get("judgement") or {}).get("row_decision") or "none") for item in fallbacks)
    selected = sum(1 for item in fallbacks if item.get("selected_candidate"))
    errors = sum(
        1
        for item in fallbacks
        if (item.get("generation") or {}).get("status") == "error"
        or (item.get("judgement") or {}).get("status") == "error"
    )
    return {
        "fallback_attempt_count": len(fallbacks),
        "fallback_selected_count": selected,
        "fallback_error_count": errors,
        "fallback_generation_status_counts": dict(sorted(generation_counts.items())),
        "fallback_judgement_decision_counts": dict(sorted(row_decisions.items())),
    }


def lookup_terms_for_case(case: BenchmarkCase) -> list[str]:
    values: list[str] = []
    for value in (case.term, case.traditional, case.simplified):
        if value:
            values.extend(lookup_variants(value))
    return list(dict.fromkeys(value for value in values if value))


def sorted_candidates(candidates: list[SenseExampleCandidate]) -> list[SenseExampleCandidate]:
    return sorted(candidates, key=lambda item: (-float(item.rank_score or item.score), len(item.zh), item.zh))


def rating_accuracy_for_candidate(
    zh: str,
    rating: dict[str, Any],
    labels: tuple[ExampleLabel, ...],
) -> dict[str, Any]:
    matching_labels = [label for label in labels if normalize_sentence(label.zh) == normalize_sentence(zh)]
    if not matching_labels:
        return {"labeled": False}
    label = matching_labels[0]
    correct = rating_matches_label(rating, label)
    return {
        "labeled": True,
        "expected_sense_index": label.sense_index,
        "expected_decision": label.decision,
        "correct": correct,
    }


def rating_matches_label(rating: dict[str, Any], label: ExampleLabel) -> bool:
    decision = str(rating.get("decision") or "").casefold()
    matched = {int(value) for value in rating.get("matched_sense_indices") or [] if is_int_like(value)}
    best = int_or_none(rating.get("best_sense_index"))
    target_matched = best == label.sense_index or label.sense_index in matched
    if label.decision == "accept":
        return decision == "accept" and target_matched
    if label.decision == "reject":
        return decision != "accept"
    return decision == label.decision


def rating_summary_payload(ratings: list[dict[str, Any]]) -> dict[str, Any]:
    """Return per-case contextual rater decision counts."""

    counts: Counter[str] = Counter()
    errors = 0
    for item in ratings:
        rating = item.get("rating") or {}
        decision = str(rating.get("decision") or "unknown").casefold()
        counts[decision] += 1
        if decision == "error":
            errors += 1
    return {
        "rating_count": len(ratings),
        "rating_decision_counts": dict(sorted(counts.items())),
        "rating_error_count": errors,
    }


def write_outcomes_payload(
    case: BenchmarkCase,
    senses: tuple[DefinitionSense, ...],
    choices: tuple[Any, ...],
    decisions: tuple[Any, ...],
    ratings: list[dict[str, Any]],
    fallback_reports: list[dict[str, Any]] | None = None,
    source_latency_classes: dict[str, str] | None = None,
    rating_thresholds: BenchmarkRaterThresholds | None = None,
) -> list[dict[str, Any]]:
    """Simulate strict split-family write outcomes for benchmark reporting."""

    source_latency_classes = source_latency_classes or {}
    rating_thresholds = rating_thresholds or BenchmarkRaterThresholds()
    choices_by_index = {int(getattr(choice, "sense_index", 0)): choice for choice in choices}
    decisions_by_index = {
        int(getattr(getattr(decision, "sense", None), "sense_index", 0)): decision
        for decision in decisions
    }
    accepted_by_sense = accepted_rating_reports_by_sense(ratings, thresholds=rating_thresholds)
    fallback_by_sense = selected_fallback_reports_by_sense(fallback_reports or [])
    rater_ran = bool(ratings)
    outcomes: list[dict[str, Any]] = []
    for sense in senses:
        choice = choices_by_index.get(sense.sense_index)
        decision = decisions_by_index.get(sense.sense_index)
        chosen = getattr(choice, "chosen", None) if choice is not None else None
        choice_reason = str(getattr(choice, "reason", "") or "")
        decision_name = str(getattr(decision, "decision", "") or "")
        decision_reasons = tuple(str(reason) for reason in getattr(decision, "reasons", ()) or ())
        drop_candidate = decision_name == "drop"
        reasons: list[str] = []
        candidate: dict[str, Any] | None = None
        accepted_rating = accepted_by_sense.get(sense.sense_index)
        selected_fallback = fallback_by_sense.get(sense.sense_index)
        fallback_payload = selected_fallback.get("selected_candidate") if selected_fallback else None
        corpus_gate = ActiveCorpusGateResult(True, "no_corpus_candidate")
        candidate_latency = ""
        if accepted_rating is not None:
            corpus_candidate = accepted_rating.get("candidate") or {}
            candidate_latency = candidate_latency_class(corpus_candidate, source_latency_classes)
            corpus_gate = active_corpus_gate_for_case(
                case,
                sense,
                sentence=str(corpus_candidate.get("zh") or ""),
                source=str(corpus_candidate.get("source") or ""),
                rated=True,
            )
        elif chosen is not None:
            candidate_latency = candidate_latency_class(chosen, source_latency_classes)
            corpus_gate = active_corpus_gate_for_case(
                case,
                sense,
                sentence=chosen.zh,
                source=chosen.source,
                rated=False,
            )
        background_candidate = candidate_latency == "batch_background"

        if accepted_rating is not None and corpus_gate.accepted and not drop_candidate and not background_candidate:
            outcome = "active_corpus"
            candidate = accepted_rating.get("candidate") or None
            reasons.append("accepted contextual corpus rating")
        elif fallback_payload is not None and not drop_candidate:
            outcome = "active_llm_fallback"
            candidate_latency = "llm"
            candidate = {
                "zh": fallback_payload.get("zh", ""),
                "en": "",
                "source": LLM_GENERATED_EXAMPLE_SOURCE,
                "corpus_group": "llm",
                "lookup_term": "",
                "score": 0.0,
                "rank_score": 0.0,
                "affinity_score": 0.0,
                "affinity_reason": "",
                "has_definition_affinity": False,
                "reason": fallback_payload.get("reason", ""),
                "ref": "",
                "example_source": LLM_GENERATED_EXAMPLE_SOURCE,
                "example_flag": LLM_GENERATED_EXAMPLE_FLAG,
            }
            reasons.append("judged generated fallback example")
        elif not rater_ran and chosen is not None and corpus_gate.accepted and not drop_candidate and not background_candidate:
            outcome = "active_corpus_unrated"
            candidate = candidate_payload(chosen)
            reasons.append("selected corpus candidate; contextual rater not run")
        elif (accepted_rating is not None or chosen is not None) and corpus_gate.accepted and not drop_candidate and background_candidate:
            outcome = "queued_corpus_replacement_candidate"
            if chosen is not None:
                candidate = candidate_payload(chosen)
            if accepted_rating is not None:
                candidate = accepted_rating.get("candidate") or candidate
            reasons.append("background-only corpus candidate queued for replacement/review")
        else:
            outcome = "suspended_unresolved"
            if chosen is not None:
                candidate = candidate_payload(chosen)
            if accepted_rating is not None:
                candidate = accepted_rating.get("candidate") or candidate
            if drop_candidate:
                reasons.append("drop candidate lacks reviewed approval in benchmark")
            elif not corpus_gate.accepted:
                reasons.append(f"active corpus gate blocked: {corpus_gate.status}")
            elif rater_ran:
                reasons.append("no accepted contextual rating for this sense")
                reasons.extend(contextual_rating_rejection_reasons_for_sense(ratings, sense.sense_index, rating_thresholds))
            elif choice_reason:
                reasons.append(choice_reason)
            else:
                reasons.append("no safe active evidence")

        if decision_reasons:
            reasons.extend(decision_reasons)
        if not corpus_gate.accepted:
            reasons.extend(corpus_gate.reasons)

        rating = (accepted_rating or {}).get("rating") or {}
        active = outcome.startswith("active_")
        suspended = outcome.startswith("suspended_") or outcome == "queued_corpus_replacement_candidate"
        queue_required = outcome in {
            "active_llm_fallback",
            "queued_corpus_replacement_candidate",
            "suspended_unresolved",
        }
        write_preview = write_preview_payload(
            case,
            sense,
            outcome=outcome,
            candidate=candidate,
            suspended=suspended,
            queue_required=queue_required,
        )
        outcomes.append(
            {
                "sense_index": sense.sense_index,
                "definition": sense.definition,
                "heuristic_decision": decision_name or "unknown",
                "outcome": outcome,
                "active": active,
                "suspended": suspended,
                "queue_required": queue_required,
                "mandatory_user_action_required": False,
                "drop_candidate_without_approval": drop_candidate,
                "candidate": candidate,
                "candidate_latency_class": candidate_latency,
                "rating_candidate_index": (accepted_rating or {}).get("candidate_index"),
                "rating_decision": rating.get("decision") if rating else None,
                "rating_confidence": rating.get("confidence") if rating else None,
                "active_corpus_gate": {
                    "accepted": corpus_gate.accepted,
                    "status": corpus_gate.status,
                    "reasons": list(corpus_gate.reasons),
                },
                "fallback_attempted": selected_fallback is not None,
                "fallback_selected": fallback_payload,
                "write_preview": write_preview,
                "reasons": list(dict.fromkeys(reason for reason in reasons if reason)),
            }
        )
    return outcomes


def selected_fallback_reports_by_sense(fallback_reports: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Return fallback reports that selected a generated candidate by sense index."""

    selected: dict[int, dict[str, Any]] = {}
    for report in fallback_reports:
        if not report.get("selected_candidate"):
            continue
        sense_index = int_or_none(report.get("sense_index"))
        if sense_index is not None:
            selected.setdefault(sense_index, report)
    return selected


def candidate_latency_class(candidate: Any, source_latency_classes: dict[str, str]) -> str:
    """Return the configured latency class for a candidate payload or object."""

    if not candidate:
        return ""
    if isinstance(candidate, dict):
        corpus_group = str(candidate.get("corpus_group") or "")
        source = str(candidate.get("source") or "")
    else:
        corpus_group = str(getattr(candidate, "corpus_group", "") or "")
        source = str(getattr(candidate, "source", "") or "")
    source_root = source.split(":", 1)[0]
    for key in (corpus_group, source, source_root):
        if key and key in source_latency_classes:
            return source_latency_classes[key]
    return "sync"


def write_preview_payload(
    case: BenchmarkCase,
    sense: DefinitionSense,
    *,
    outcome: str,
    candidate: dict[str, Any] | None,
    suspended: bool,
    queue_required: bool,
) -> dict[str, Any]:
    """Return the benchmark's strict split write preview for one sense."""

    candidate = candidate or {}
    example_source = str(candidate.get("example_source") or "")
    example_flag = str(candidate.get("example_flag") or "")
    if not example_source and candidate:
        example_source, example_flag = example_fields_from_payload(candidate)

    tags = [
        "sense-split-migrated",
        f"sense-split-s{sense.sense_index}",
    ]
    if sense.sense_index == 1:
        tags.append("sense-split-primary")
    else:
        tags.append("sense-split-new")

    if outcome in {"active_corpus", "active_corpus_unrated"}:
        tags.append("sense-split-corpus-backed")
        if outcome == "active_corpus":
            tags.append("sense-split-llm-matched")
    elif outcome == "active_llm_fallback":
        tags.extend(["sense-split-llm-fallback", "sense-split-needs-corpus-replacement"])
    elif outcome == "queued_corpus_replacement_candidate":
        tags.extend(["sense-split-suspended", "sense-split-needs-corpus-replacement", "sense-split-review-needed"])
    elif outcome == "suspended_unresolved":
        tags.extend(["sense-split-suspended", "sense-split-unresolved", "sense-split-needs-corpus", "sense-split-review-needed"])

    return {
        "strict_note_key": strict_note_key_preview(case, sense),
        "sense_index": sense.sense_index,
        "suspend": suspended,
        "replacement_queue_required": queue_required,
        "example_source": example_source,
        "example_flag": example_flag,
        "tags": list(dict.fromkeys(tags)),
    }


def strict_note_key_preview(case: BenchmarkCase, sense: DefinitionSense) -> str:
    """Return a stable benchmark preview of the strict split note key."""

    separator = "\u241f"
    primary = case.traditional or case.term
    secondary = case.simplified
    pos_key = dictionary_entries.normalize_pos_key(case.pos) or case.pos.casefold()
    return separator.join([primary, secondary, case.pinyin, pos_key, f"s{sense.sense_index}"])


def example_fields_from_payload(candidate: dict[str, Any]) -> tuple[str, str]:
    """Return projected example fields from a candidate payload."""

    source = str(candidate.get("source") or "")
    corpus_group = str(candidate.get("corpus_group") or "")
    if source == LLM_GENERATED_EXAMPLE_SOURCE or corpus_group == LLM_GENERATED_EXAMPLE_SOURCE:
        return LLM_GENERATED_EXAMPLE_SOURCE, LLM_GENERATED_EXAMPLE_FLAG
    return anki_example_field_metadata(source=source or corpus_group, flag=source)


def active_corpus_gate_for_case(
    case: BenchmarkCase,
    sense: DefinitionSense,
    *,
    sentence: str,
    source: str = "",
    rated: bool = False,
) -> ActiveCorpusGateResult:
    """Return whether corpus evidence can activate a strict split sibling."""

    del sense, source, rated
    text = normalize_sentence(sentence)
    if not text:
        return ActiveCorpusGateResult(False, "missing_sentence", ("candidate sentence is empty",))
    if dictionary_entries.normalize_pos_key(case.pos) != "verb":
        return ActiveCorpusGateResult(True, "non_verb")

    variants = target_variants_for_gate(case)
    if not variants:
        return ActiveCorpusGateResult(True, "no_target_variants")
    if not any(variant in text for variant in variants):
        return ActiveCorpusGateResult(False, "target_missing", ("target term is not present in candidate sentence",))

    reasons = verb_nominalization_reasons(text, variants)
    if reasons:
        return ActiveCorpusGateResult(False, "verb_nominalized_corpus_use", tuple(reasons))
    return ActiveCorpusGateResult(True, "verb_surface_ok")


def target_variants_for_gate(case: BenchmarkCase) -> tuple[str, ...]:
    values: list[str] = []
    for value in (case.term, case.traditional, case.simplified):
        if value:
            values.extend(lookup_variants(value))
    unique = list(dict.fromkeys(item for item in values if item))
    return tuple(sorted(unique, key=len, reverse=True))


def verb_nominalization_reasons(sentence: str, variants: tuple[str, ...]) -> list[str]:
    """Return deterministic reasons that a Verb target is used noun-like."""

    reasons: list[str] = []
    cjk_or_particle = r"[\u3400-\u9fff的了過过之其該该此最終终]"
    light_verbs = (
        "作出",
        "做出",
        "給出",
        "给出",
        "下達",
        "下达",
        "宣布",
        "執行",
        "执行",
        "推翻",
        "撤銷",
        "撤销",
        "維持",
        "维持",
        "提出",
        "進行",
        "进行",
        "建立",
        "形成",
        "產生",
        "产生",
        "獲得",
        "获得",
        "得到",
        "具有",
        "有",
    )
    determiner_prefixes = (
        "此",
        "該",
        "该",
        "本",
        "這",
        "这",
        "那",
        "前",
        "後",
        "后",
    )
    classifier_prefixes = ("項", "项", "份", "個", "个", "件", "次", "種", "种", "道")
    identity_prefixes = (
        "身份",
        "身分",
        "國家",
        "国家",
        "文化",
        "民族",
        "族群",
        "性別",
        "性别",
        "政治",
        "宗教",
        "社會",
        "社会",
        "國族",
        "国族",
        "自我",
        "集體",
        "集体",
    )
    noun_compound_prefixes = (
        "一審",
        "一审",
        "二審",
        "二审",
        "三審",
        "三审",
        "終審",
        "终审",
        "再審",
        "再审",
        "初審",
        "初审",
        "無罪",
        "无罪",
        "有罪",
        "死刑",
        "民事",
        "刑事",
        "行政",
        "最終",
        "最终",
        "初步",
        "正式",
    )
    nominal_suffixes = ("感", "者", "性", "度", "化", "狀態", "状态", "現象", "现象")
    nominal_followers = (
        "宣布",
        "宣判",
        "下來",
        "下来",
        "生效",
        "出爐",
        "出炉",
        "確定",
        "确定",
        "公布",
        "撤銷",
        "撤销",
        "維持",
        "维持",
        "十分",
        "是",
        "為",
        "为",
        "在",
        "中",
        "前",
        "後",
        "后",
        "結果",
        "结果",
        "理由",
        "內容",
        "内容",
        "原文",
    )
    for variant in variants:
        escaped = re.escape(variant)
        if re.search(rf"的\s*{escaped}", sentence):
            reasons.append(f"`的{variant}` noun-phrase pattern")
        if re.search(
            rf"(?:{'|'.join(map(re.escape, determiner_prefixes))})"
            rf"\s*(?:{'|'.join(map(re.escape, classifier_prefixes))})?\s*{escaped}",
            sentence,
        ):
            reasons.append(f"determiner/classifier noun phrase ending in `{variant}`")
        if re.search(rf"(?:{'|'.join(map(re.escape, identity_prefixes))})\s*{escaped}", sentence):
            reasons.append(f"`...{variant}` identity/category compound")
        if re.search(rf"(?:{'|'.join(map(re.escape, noun_compound_prefixes))})\s*{escaped}", sentence):
            reasons.append(f"`...{variant}` legal/status noun compound")
        if re.search(rf"{escaped}\s*(?:{'|'.join(map(re.escape, nominal_suffixes))})", sentence):
            reasons.append(f"`{variant}...` nominalized compound")
        if re.search(rf"{escaped}\s*(?:{'|'.join(map(re.escape, nominal_followers))})", sentence):
            reasons.append(f"`{variant}...` noun-subject/follow-up pattern")
        if re.search(rf"(?:{'|'.join(map(re.escape, light_verbs))})\s*{cjk_or_particle}{{0,8}}{escaped}", sentence):
            reasons.append(f"light-verb object pattern ending in `{variant}`")
    return list(dict.fromkeys(reasons))


def rater_thresholds_from_args(args: argparse.Namespace) -> BenchmarkRaterThresholds:
    """Return benchmark contextual rating thresholds from CLI args."""

    return BenchmarkRaterThresholds(
        min_confidence=float(getattr(args, "rater_min_confidence", DEFAULT_RATER_MIN_CONFIDENCE)),
        min_sense_score=float(getattr(args, "rater_min_sense_score", DEFAULT_RATER_MIN_SENSE_SCORE)),
        min_pos_score=float(getattr(args, "rater_min_pos_score", DEFAULT_RATER_MIN_POS_SCORE)),
        min_usefulness_score=float(getattr(args, "rater_min_usefulness_score", DEFAULT_RATER_MIN_USEFULNESS_SCORE)),
    )


def accepted_rating_reports_by_sense(
    ratings: list[dict[str, Any]],
    *,
    thresholds: BenchmarkRaterThresholds | None = None,
) -> dict[int, dict[str, Any]]:
    """Return best-sense-only accepted contextual rating reports by sense index."""

    thresholds = thresholds or BenchmarkRaterThresholds()
    accepted: dict[int, list[dict[str, Any]]] = {}
    for report in ratings:
        rating = report.get("rating") or {}
        best = int_or_none(rating.get("best_sense_index"))
        if best is None:
            continue
        if not rating_passes_thresholds_for_sense(report, best, thresholds):
            continue
        accepted.setdefault(best, []).append(report)
    return {
        sense_index: sorted(reports, key=lambda report: contextual_rating_sort_key(report), reverse=True)[0]
        for sense_index, reports in accepted.items()
    }


def rating_passes_thresholds_for_sense(
    report: dict[str, Any],
    sense_index: int,
    thresholds: BenchmarkRaterThresholds,
) -> bool:
    """Return whether a contextual rating can auto-activate one target sense."""

    rating = report.get("rating") or {}
    if str(rating.get("decision") or "").casefold() != "accept":
        return False
    if "label_error" in rating:
        return False
    if int_or_none(rating.get("best_sense_index")) != sense_index:
        return False
    return not rating_threshold_failures(rating, thresholds)


def rating_threshold_failures(rating: dict[str, Any], thresholds: BenchmarkRaterThresholds) -> list[str]:
    """Return threshold names that a rating fails."""

    failures: list[str] = []
    if float(rating.get("confidence") or 0.0) < thresholds.min_confidence:
        failures.append(f"confidence<{thresholds.min_confidence:g}")
    if float(rating.get("sense_score") or 0.0) < thresholds.min_sense_score:
        failures.append(f"sense_score<{thresholds.min_sense_score:g}")
    if float(rating.get("pos_score") or 0.0) < thresholds.min_pos_score:
        failures.append(f"pos_score<{thresholds.min_pos_score:g}")
    if float(rating.get("usefulness_score") or 0.0) < thresholds.min_usefulness_score:
        failures.append(f"usefulness_score<{thresholds.min_usefulness_score:g}")
    return failures


def contextual_rating_sort_key(report: dict[str, Any]) -> tuple[float, ...]:
    """Return sort key for selecting the strongest accepted contextual rating."""

    rating = report.get("rating") or {}
    candidate = report.get("candidate") or {}
    return (
        float(rating.get("sense_score") or 0.0),
        float(rating.get("usefulness_score") or 0.0),
        float(rating.get("confidence") or 0.0),
        float(rating.get("pos_score") or 0.0),
        float(candidate.get("rank_score") or 0.0),
        float(candidate.get("score") or 0.0),
        -float(len(str(candidate.get("zh") or ""))),
    )


def contextual_rating_rejection_reasons_for_sense(
    ratings: list[dict[str, Any]],
    sense_index: int,
    thresholds: BenchmarkRaterThresholds,
) -> list[str]:
    """Return compact review reasons when ratings did not safely accept a sense."""

    reasons: list[str] = []
    for report in ratings:
        rating = report.get("rating") or {}
        decision = str(rating.get("decision") or "").casefold()
        best = int_or_none(rating.get("best_sense_index"))
        matched = {int(value) for value in rating.get("matched_sense_indices") or [] if is_int_like(value)}
        failures = rating_threshold_failures(rating, thresholds)
        if decision == "accept" and best == sense_index and failures:
            reasons.append("contextual rating below threshold: " + ", ".join(failures))
        elif decision == "accept" and best is None and sense_index in matched:
            reasons.append("contextual rating matched this sense without a best sense")
        elif decision == "accept" and sense_index in matched and best != sense_index:
            reasons.append("contextual rating matched this sense but chose a different best sense")
    return list(dict.fromkeys(reasons))


def write_outcome_summary_payload(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Return per-case strict split-family write outcome counts."""

    counts = Counter(str(outcome.get("outcome") or "unknown") for outcome in outcomes)
    gate_counts = Counter(
        str((outcome.get("active_corpus_gate") or {}).get("status") or "missing")
        for outcome in outcomes
        if outcome.get("active_corpus_gate")
    )
    active_count = sum(1 for outcome in outcomes if outcome.get("active"))
    suspended_count = sum(1 for outcome in outcomes if outcome.get("suspended"))
    queue_count = sum(1 for outcome in outcomes if outcome.get("queue_required"))
    user_action_count = sum(1 for outcome in outcomes if outcome.get("mandatory_user_action_required"))
    drop_candidate_count = sum(1 for outcome in outcomes if outcome.get("drop_candidate_without_approval"))
    gate_blocked_count = sum(
        1
        for outcome in outcomes
        if outcome.get("active_corpus_gate") and not (outcome.get("active_corpus_gate") or {}).get("accepted")
    )
    return {
        "sense_outcome_count": len(outcomes),
        "write_outcome_counts": dict(sorted(counts.items())),
        "active_sense_count": active_count,
        "suspended_sense_count": suspended_count,
        "suspended_unresolved_count": counts.get("suspended_unresolved", 0),
        "queued_replacement_count": counts.get("queued_corpus_replacement_candidate", 0),
        "queue_required_count": queue_count,
        "mandatory_user_action_required_count": user_action_count,
        "drop_candidate_without_approval_count": drop_candidate_count,
        "active_corpus_gate_blocked_count": gate_blocked_count,
        "active_corpus_gate_status_counts": dict(sorted(gate_counts.items())),
    }


def write_outcome_accuracy_payload(
    case: BenchmarkCase,
    outcomes: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return gold-label accuracy for simulated active write outcomes."""

    active_labeled = 0
    active_correct = 0
    false_active_rejects = 0
    active_wrong_sense = 0
    suspended_labeled_accepts = 0
    for outcome in outcomes:
        candidate = outcome.get("candidate") or {}
        label = label_for_sentence(case.labels, str(candidate.get("zh") or ""))
        if label is None:
            continue
        if outcome.get("active"):
            active_labeled += 1
            if label.decision == "reject":
                false_active_rejects += 1
            elif label.decision == "accept" and label.sense_index == int(outcome.get("sense_index") or 0):
                active_correct += 1
            else:
                active_wrong_sense += 1
        elif label.decision == "accept" and label.sense_index == int(outcome.get("sense_index") or 0):
            suspended_labeled_accepts += 1
    return {
        "active_labeled_outcomes": active_labeled,
        "active_labeled_correct": active_correct,
        "active_labeled_accuracy": (active_correct / active_labeled) if active_labeled else None,
        "false_active_labeled_rejects": false_active_rejects,
        "active_wrong_sense_labeled_accepts": active_wrong_sense,
        "suspended_labeled_accepts": suspended_labeled_accepts,
    }


def accuracy_payload(
    case: BenchmarkCase,
    senses: tuple[DefinitionSense, ...],
    ratings: list[dict[str, Any]],
) -> dict[str, Any]:
    split_count_correct = None
    if case.expected_sense_count is not None:
        split_count_correct = len(senses) == case.expected_sense_count
    labeled_ratings = [item["accuracy"] for item in ratings if (item.get("accuracy") or {}).get("labeled")]
    correct_ratings = [item for item in labeled_ratings if item.get("correct")]
    missing_labels = [
        label.zh
        for label in case.labels
        if all(normalize_sentence(label.zh) != normalize_sentence((rating.get("candidate") or {}).get("zh", "")) for rating in ratings)
    ]
    return {
        "split_count_labeled": case.expected_sense_count is not None,
        "expected_sense_count": case.expected_sense_count,
        "actual_sense_count": len(senses),
        "split_count_correct": split_count_correct,
        "rating_label_count": len(case.labels),
        "rated_labeled_candidates": len(labeled_ratings),
        "rating_correct": len(correct_ratings),
        "rating_accuracy": (len(correct_ratings) / len(labeled_ratings)) if labeled_ratings else None,
        "missing_labeled_sentences": missing_labels,
    }


def build_report(
    args: argparse.Namespace,
    sources: tuple[BenchmarkSource, ...],
    case_reports: list[dict[str, Any]],
    elapsed: float,
    pos_filter: PosFilterConfig,
) -> dict[str, Any]:
    summary = summary_payload(case_reports, elapsed)
    return {
        "schema_version": SCHEMA_VERSION,
        "environment": environment_payload(args, pos_filter),
        "inputs": {
            "input": args.input,
            "preset": args.preset,
            "acceptance_profile": args.acceptance_profile,
            "repeat": args.repeat,
            "min_duration_seconds": args.min_duration_seconds,
            "max_duration_seconds": args.max_duration_seconds,
            "kaikki_definitions": args.kaikki_definitions,
            "kaikki_max_definitions": args.kaikki_max_definitions,
            "candidate_limit": args.candidate_limit,
            "max_results_per_source": args.max_results_per_source,
            "provider_probe_candidates": args.provider_probe_candidates,
            "source_scheduling": args.source_scheduling,
            "background_workers": args.background_workers,
            "background_wait_seconds": args.background_wait_seconds,
            "max_corpus_keys_per_source": args.max_corpus_keys_per_source,
            "query_timeout": args.query_timeout,
            "sqlite_immutable": args.sqlite_immutable,
            "case_timeout_seconds": args.case_timeout_seconds,
            "source_balanced": args.source_balanced,
            "pos_filter": args.pos_filter,
            "opus_local_index": args.opus_local_index,
            "wmt_index": args.wmt_index,
            "opus_cache_dir": args.opus_cache_dir,
            "opus_corpus": args.opus_corpus or list(DEFAULT_OPUS_CORPORA),
            "opus_base_url": args.opus_base_url,
            "opus_showmax": args.opus_showmax,
            "opus_delay": args.opus_delay,
            "opus_timeout": args.opus_timeout,
            "opus_include_cue_queries": args.opus_include_cue_queries,
            "opus_english_bridge": args.opus_english_bridge,
            "opus_max_english_queries": args.opus_max_english_queries,
            "opus_max_candidates": args.opus_max_candidates,
            "run_rater": args.run_rater,
            "rater_provider": args.rater_provider if args.run_rater else "",
            "rater_model": args.rater_model if args.run_rater else "",
            "rater_temperature": args.rater_temperature if args.run_rater else None,
            "rater_top_p": args.rater_top_p if args.run_rater else None,
            "rater_top_k": args.rater_top_k if args.run_rater else None,
            "rater_seed": args.rater_seed if args.run_rater else None,
            "rater_num_predict": args.rater_num_predict if args.run_rater else None,
            "rater_thinking": args.rater_thinking if args.run_rater else None,
            "rater_cache": args.rater_cache if args.run_rater else "",
            "rater_thresholds": asdict(rater_thresholds_from_args(args)) if args.run_rater else {},
            "run_fallback": args.run_fallback,
            "fallback_provider": args.fallback_provider if args.run_fallback else "",
            "fallback_model": args.fallback_model if args.run_fallback else "",
            "fallback_generation_model": args.fallback_generation_model if args.run_fallback else "",
            "fallback_judge_model": args.fallback_judge_model if args.run_fallback else "",
            "fallback_timeout": args.fallback_timeout if args.run_fallback else None,
            "fallback_candidate_count": args.fallback_candidate_count if args.run_fallback else None,
            "fallback_cache": args.fallback_cache if args.run_fallback else "",
            "fallback_thinking": args.fallback_thinking if args.run_fallback else None,
            "enforce_acceptance_gates": args.enforce_acceptance_gates,
            "max_false_active": args.max_false_active,
            "max_suspended_unresolved_rate": args.max_suspended_unresolved_rate,
            "max_query_timeout_reports": args.max_query_timeout_reports,
            "min_active_labeled_accuracy": args.min_active_labeled_accuracy,
            "max_drop_candidates_without_approval": args.max_drop_candidates_without_approval,
            "max_drop_decision_rate": args.max_drop_decision_rate,
            "max_case_timeouts": args.max_case_timeouts,
            "max_fallback_error_count": args.max_fallback_error_count,
            "min_split_family_created_rate": args.min_split_family_created_rate,
            "min_fallback_selected_rate": args.min_fallback_selected_rate,
        },
        "sources": [source_payload(source) for source in sources],
        "summary": summary,
        "acceptance_gates": acceptance_gates_payload(args, summary),
        "cases": case_reports,
    }


def environment_payload(args: argparse.Namespace, pos_filter: PosFilterConfig) -> dict[str, Any]:
    """Return environment details that affect benchmark reproducibility."""

    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "workspace_root": str(WORKSPACE_ROOT),
        "data_dir": str(DATA_DIR),
        "docker_image": os.getenv("ANKI_BUILDER_IMAGE_TAG", ""),
        "runtime_env": os.getenv("ANKI_BUILDER_ENV", ""),
        "rater_provider": args.rater_provider if args.run_rater else "",
        "fallback_provider": args.fallback_provider if args.run_fallback else "",
        "ollama_base_url": args.ollama_base_url if args.run_rater and args.rater_provider == "ollama" else "",
        "fallback_base_url": (
            str(args.fallback_base_url or args.ollama_base_url)
            if args.run_fallback and args.fallback_provider == "ollama"
            else ""
        ),
        "sqlite_immutable": args.sqlite_immutable,
        "pos_filter": {
            "requested": pos_filter.requested,
            "effective": pos_filter.effective,
            "hanlp_available": pos_filter.hanlp_available,
            "fallback_on_error": pos_filter.fallback_on_error,
            "load_seconds": pos_filter.load_seconds,
            "reason": pos_filter.reason,
        },
    }


def source_payload(source: BenchmarkSource) -> dict[str, Any]:
    """Return static metadata for one configured source."""

    if isinstance(source, OpusCwbSource):
        return {
            "label": source.label,
            "source_type": "opus_cwb",
            "latency_class": source.latency_class,
            "exists": True,
            "size_bytes": 0,
            "size_mb": 0,
            "searcher": "OpusCwbSource",
            "index_path": "",
            "base_url": source.base_url,
            "cache_dir": str(source.cache_dir),
            "corpora": list(source.corpora),
            "showmax": source.showmax,
            "timeout": source.timeout,
            "delay": source.delay,
            "english_bridge": source.english_bridge,
        }
    exists = source.index_path.exists()
    size_bytes = source.index_path.stat().st_size if exists else 0
    return {
        "label": source.label,
        "source_type": source.source_type,
        "latency_class": source.latency_class,
        "index_path": str(source.index_path),
        "exists": exists,
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / 1_000_000, 3) if size_bytes else 0,
        "searcher": source.searcher_cls.__name__,
    }


def corpus_provider_probe_payload(
    case: BenchmarkCase,
    sources: tuple[BenchmarkSource, ...],
    candidates: list[SenseExampleCandidate],
    source_reports: list[dict[str, Any]],
    *,
    source_latency_classes: dict[str, str],
    candidate_limit: int,
) -> dict[str, Any]:
    """Return the generic add/edit corpus-provider view for one benchmark case."""

    retained_candidates = [
        corpus_provider_candidate_payload(candidate, source_latency_classes=source_latency_classes)
        for candidate in sorted_candidates(candidates)[: max(0, candidate_limit)]
    ]
    source_policies = [corpus_provider_source_policy_payload(source) for source in sources]
    report_rows = [corpus_provider_source_report_payload(report) for report in source_reports]
    return {
        "contract_version": CORPUS_PROVIDER_CONTRACT_VERSION,
        "scope": "generic_add_edit_corpus_lookup",
        "term": case.term,
        "traditional": case.traditional,
        "simplified": case.simplified,
        "part_of_speech": case.pos,
        "lookup_terms": lookup_terms_for_case(case),
        "source_policies": source_policies,
        "source_reports": report_rows,
        "candidate_count": len(candidates),
        "retained_candidate_count": len(retained_candidates),
        "candidates": retained_candidates,
        "summary": corpus_provider_probe_summary_payload(
            source_policies,
            report_rows,
            retained_candidates,
            total_candidate_count=len(candidates),
        ),
    }


def corpus_provider_source_policy_payload(source: BenchmarkSource) -> dict[str, Any]:
    """Return the source policy shape that future add/edit providers should expose."""

    latency_class = source.latency_class
    sync_allowed = latency_class == "sync"
    return {
        "contract_version": CORPUS_PROVIDER_CONTRACT_VERSION,
        "source": source.label,
        "source_type": source_type_for_source(source),
        "latency_class": latency_class,
        "allowed_in_sync_path": sync_allowed,
        "allowed_in_background_path": True,
        "background_only": not sync_allowed,
        "requires_review_before_auto_apply": not sync_allowed,
        "evidence_kind": "corpus_example",
        "example_source": "corpus",
    }


def corpus_provider_source_report_payload(report: dict[str, Any]) -> dict[str, Any]:
    """Return source execution status without embedding source-specific debug detail."""

    error_count = int(report.get("errors") or 0)
    if report.get("error"):
        error_count += 1
    return {
        "source": str(report.get("source") or ""),
        "source_type": str(report.get("source_type") or ""),
        "latency_class": str(report.get("latency_class") or ""),
        "missing": bool(report.get("missing")),
        "skipped": bool(report.get("skipped")),
        "skip_reason": str(report.get("skip_reason") or ""),
        "background": bool(report.get("background")),
        "started_before_foreground": bool(report.get("started_before_foreground")),
        "completed_after_foreground": bool(report.get("completed_after_foreground")),
        "seconds": float(report.get("seconds") or 0.0),
        "scored_candidates": int(report.get("scored_candidates") or 0),
        "accepted_candidates": int(report.get("accepted_candidates") or 0),
        "pos_rejected_candidates": int(report.get("pos_rejected_candidates") or 0),
        "term_missing_candidates": int(report.get("term_missing_candidates") or 0),
        "duplicate_candidates": int(report.get("duplicate_candidates") or 0),
        "query_timeouts": int(report.get("query_timeouts") or 0),
        "errors": error_count,
    }


def corpus_provider_candidate_payload(
    candidate: SenseExampleCandidate,
    *,
    source_latency_classes: dict[str, str],
) -> dict[str, Any]:
    """Return one candidate using the generic add/edit corpus-provider contract."""

    payload = candidate_payload(candidate)
    latency_class = candidate_latency_class(payload, source_latency_classes)
    sync_allowed = latency_class == "sync"
    payload.update(
        {
            "contract_version": CORPUS_PROVIDER_CONTRACT_VERSION,
            "evidence_kind": "corpus_example",
            "latency_class": latency_class,
            "allowed_in_sync_path": sync_allowed,
            "allowed_in_background_path": True,
            "background_only": not sync_allowed,
            "requires_review_before_auto_apply": not sync_allowed,
            "add_edit_policy": "sync_candidate" if sync_allowed else "background_review_candidate",
        }
    )
    return payload


def corpus_provider_probe_summary_payload(
    source_policies: list[dict[str, Any]],
    source_reports: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    *,
    total_candidate_count: int,
) -> dict[str, Any]:
    """Return counters for the generic add/edit corpus-provider probe."""

    source_latency_counts = Counter(str(policy.get("latency_class") or "unknown") for policy in source_policies)
    candidate_latency_counts = Counter(str(candidate.get("latency_class") or "unknown") for candidate in candidates)
    candidate_source_counts = Counter(candidate_source_summary_key(candidate) for candidate in candidates)
    return {
        "source_count": len(source_policies),
        "sync_source_count": sum(1 for policy in source_policies if policy.get("allowed_in_sync_path")),
        "background_only_source_count": sum(1 for policy in source_policies if policy.get("background_only")),
        "missing_source_count": sum(1 for report in source_reports if report.get("missing")),
        "skipped_source_count": sum(1 for report in source_reports if report.get("skipped")),
        "error_source_count": sum(1 for report in source_reports if int(report.get("errors") or 0) > 0),
        "query_timeout_count": sum(int(report.get("query_timeouts") or 0) for report in source_reports),
        "candidate_count": total_candidate_count,
        "retained_candidate_count": len(candidates),
        "sync_candidate_count": sum(1 for candidate in candidates if candidate.get("allowed_in_sync_path")),
        "background_only_candidate_count": sum(1 for candidate in candidates if candidate.get("background_only")),
        "review_required_candidate_count": sum(
            1 for candidate in candidates if candidate.get("requires_review_before_auto_apply")
        ),
        "source_latency_class_counts": dict(sorted(source_latency_counts.items())),
        "candidate_latency_class_counts": dict(sorted(candidate_latency_counts.items())),
        "candidate_source_counts": dict(sorted(candidate_source_counts.items())),
    }


def source_type_for_source(source: BenchmarkSource) -> str:
    """Return the stable source type string for a configured benchmark source."""

    if isinstance(source, OpusCwbSource):
        return "opus_cwb"
    return source.source_type


def summary_payload(case_reports: list[dict[str, Any]], elapsed: float) -> dict[str, Any]:
    timings = [timing for case in case_reports for timing in case.get("timings") or []]
    split_labeled = [case for case in case_reports if (case.get("accuracy") or {}).get("split_count_labeled")]
    split_correct = [case for case in split_labeled if (case.get("accuracy") or {}).get("split_count_correct")]
    rating_accuracy_rows = [
        rating.get("accuracy") or {}
        for case in case_reports
        for rating in case.get("ratings") or []
        if (rating.get("accuracy") or {}).get("labeled")
    ]
    rating_correct = [row for row in rating_accuracy_rows if row.get("correct")]
    decision_counts: Counter[str] = Counter()
    rating_decision_counts: Counter[str] = Counter()
    write_outcome_counts: Counter[str] = Counter()
    fallback_generation_counts: Counter[str] = Counter()
    fallback_judgement_counts: Counter[str] = Counter()
    active_corpus_gate_counts: Counter[str] = Counter()
    active_example_source_counts: Counter[str] = Counter()
    gate_blocked_source_counts: Counter[str] = Counter()
    rating_error_count = 0
    rating_count = 0
    fallback_attempt_count = 0
    fallback_selected_count = 0
    fallback_error_count = 0
    corpus_provider_candidate_count = 0
    corpus_provider_retained_candidate_count = 0
    corpus_provider_sync_candidate_count = 0
    corpus_provider_background_candidate_count = 0
    corpus_provider_review_required_candidate_count = 0
    corpus_provider_candidate_sources: Counter[str] = Counter()
    total_write_outcomes = 0
    active_sense_outcomes = 0
    suspended_unresolved_outcomes = 0
    queued_replacement_outcomes = 0
    queue_required_outcomes = 0
    mandatory_user_action_required = 0
    drop_candidates_without_approval = 0
    active_corpus_gate_blocked = 0
    false_active_labeled_rejects = 0
    active_labeled_outcomes = 0
    active_labeled_correct = 0
    split_family_created_cases = 0
    for case in case_reports:
        for decision in case.get("decisions") or []:
            decision_counts[str(decision.get("decision") or "unknown")] += 1
        for rating_report in case.get("ratings") or []:
            rating = rating_report.get("rating") or {}
            rating_decision = str(rating.get("decision") or "unknown").casefold()
            rating_decision_counts[rating_decision] += 1
            rating_count += 1
            if rating_decision == "error":
                rating_error_count += 1
        outcomes = case.get("write_outcomes") or []
        if outcomes and len(outcomes) == int(((case.get("split") or {}).get("actual_sense_count") or 0)):
            split_family_created_cases += 1
        for outcome in outcomes:
            write_outcome_counts[str(outcome.get("outcome") or "unknown")] += 1
            total_write_outcomes += 1
            active_sense_outcomes += int(bool(outcome.get("active")))
            suspended_unresolved_outcomes += int(outcome.get("outcome") == "suspended_unresolved")
            queued_replacement_outcomes += int(outcome.get("outcome") == "queued_corpus_replacement_candidate")
            queue_required_outcomes += int(bool(outcome.get("queue_required")))
            mandatory_user_action_required += int(bool(outcome.get("mandatory_user_action_required")))
            drop_candidates_without_approval += int(bool(outcome.get("drop_candidate_without_approval")))
            gate = outcome.get("active_corpus_gate") or {}
            if gate:
                active_corpus_gate_counts[str(gate.get("status") or "unknown")] += 1
                active_corpus_gate_blocked += int(not bool(gate.get("accepted")))
                if not bool(gate.get("accepted")):
                    candidate = outcome.get("candidate") or {}
                    gate_blocked_source_counts[candidate_source_summary_key(candidate)] += 1
            if outcome.get("active"):
                candidate = outcome.get("candidate") or {}
                active_example_source_counts[candidate_source_summary_key(candidate)] += 1
        outcome_accuracy = case.get("write_outcome_accuracy") or {}
        false_active_labeled_rejects += int(outcome_accuracy.get("false_active_labeled_rejects") or 0)
        active_labeled_outcomes += int(outcome_accuracy.get("active_labeled_outcomes") or 0)
        active_labeled_correct += int(outcome_accuracy.get("active_labeled_correct") or 0)
        fallback_summary = case.get("fallback_summary") or {}
        fallback_attempt_count += int(fallback_summary.get("fallback_attempt_count") or 0)
        fallback_selected_count += int(fallback_summary.get("fallback_selected_count") or 0)
        fallback_error_count += int(fallback_summary.get("fallback_error_count") or 0)
        fallback_generation_counts.update(fallback_summary.get("fallback_generation_status_counts") or {})
        fallback_judgement_counts.update(fallback_summary.get("fallback_judgement_decision_counts") or {})
        provider_summary = (case.get("corpus_provider_probe") or {}).get("summary") or {}
        corpus_provider_candidate_count += int(provider_summary.get("candidate_count") or 0)
        corpus_provider_retained_candidate_count += int(provider_summary.get("retained_candidate_count") or 0)
        corpus_provider_sync_candidate_count += int(provider_summary.get("sync_candidate_count") or 0)
        corpus_provider_background_candidate_count += int(provider_summary.get("background_only_candidate_count") or 0)
        corpus_provider_review_required_candidate_count += int(
            provider_summary.get("review_required_candidate_count") or 0
        )
        corpus_provider_candidate_sources.update(provider_summary.get("candidate_source_counts") or {})
    filter_counts: Counter[str] = Counter()
    skipped_sources = 0
    missing_sources = 0
    background_sources = 0
    term_error_reports = 0
    query_timeout_reports = 0
    timed_out_cases = 0
    source_latency_class_counts: Counter[str] = Counter()
    for case in case_reports:
        if case.get("case_timeout_reached"):
            timed_out_cases += 1
        for source in case.get("sources") or []:
            source_latency_class_counts[str(source.get("latency_class") or "unknown")] += 1
            if source.get("background"):
                background_sources += 1
            if source.get("missing"):
                missing_sources += 1
            if source.get("skipped"):
                skipped_sources += 1
            query_timeout_reports += int(source.get("query_timeouts") or 0)
            filter_counts.update(source.get("pos_filter_status_counts") or {})
            for term in source.get("terms") or []:
                if term.get("error"):
                    term_error_reports += 1
    total_sense_decisions = sum(decision_counts.values())
    keep_or_review = decision_counts.get("keep", 0) + decision_counts.get("review", 0)
    drops = decision_counts.get("drop", 0)
    return {
        "case_runs": len(case_reports),
        "elapsed_seconds": round(elapsed, 6),
        "case_timeouts": timed_out_cases,
        "missing_source_reports": missing_sources,
        "skipped_source_reports": skipped_sources,
        "term_error_reports": term_error_reports,
        "query_timeout_reports": query_timeout_reports,
        "split_count_labeled": len(split_labeled),
        "split_count_correct": len(split_correct),
        "split_count_accuracy": (len(split_correct) / len(split_labeled)) if split_labeled else None,
        "rating_labeled_candidates": len(rating_accuracy_rows),
        "rating_correct": len(rating_correct),
        "rating_accuracy": (len(rating_correct) / len(rating_accuracy_rows)) if rating_accuracy_rows else None,
        "decision_counts": dict(sorted(decision_counts.items())),
        "keep_or_review_decisions": keep_or_review,
        "drop_decisions": drops,
        "drop_decision_rate": (drops / total_sense_decisions) if total_sense_decisions else None,
        "split_family_created_cases": split_family_created_cases,
        "split_family_created_rate": (split_family_created_cases / len(case_reports)) if case_reports else None,
        "write_outcome_counts": dict(sorted(write_outcome_counts.items())),
        "sense_write_outcomes": total_write_outcomes,
        "active_sense_outcomes": active_sense_outcomes,
        "suspended_unresolved_outcomes": suspended_unresolved_outcomes,
        "queued_replacement_outcomes": queued_replacement_outcomes,
        "suspended_unresolved_rate": (
            suspended_unresolved_outcomes / total_write_outcomes
        ) if total_write_outcomes else None,
        "queue_required_outcomes": queue_required_outcomes,
        "mandatory_user_action_required": mandatory_user_action_required,
        "drop_candidates_without_approval": drop_candidates_without_approval,
        "active_corpus_gate_blocked": active_corpus_gate_blocked,
        "active_corpus_gate_status_counts": dict(sorted(active_corpus_gate_counts.items())),
        "active_example_source_counts": dict(sorted(active_example_source_counts.items())),
        "active_corpus_gate_blocked_source_counts": dict(sorted(gate_blocked_source_counts.items())),
        "false_active_labeled_rejects": false_active_labeled_rejects,
        "active_labeled_outcomes": active_labeled_outcomes,
        "active_labeled_correct": active_labeled_correct,
        "active_labeled_accuracy": (
            active_labeled_correct / active_labeled_outcomes
        ) if active_labeled_outcomes else None,
        "fallback_attempt_count": fallback_attempt_count,
        "fallback_selected_count": fallback_selected_count,
        "fallback_error_count": fallback_error_count,
        "fallback_generation_status_counts": dict(sorted(fallback_generation_counts.items())),
        "fallback_judgement_decision_counts": dict(sorted(fallback_judgement_counts.items())),
        "corpus_provider_candidate_count": corpus_provider_candidate_count,
        "corpus_provider_retained_candidate_count": corpus_provider_retained_candidate_count,
        "corpus_provider_sync_candidate_count": corpus_provider_sync_candidate_count,
        "corpus_provider_background_only_candidate_count": corpus_provider_background_candidate_count,
        "corpus_provider_review_required_candidate_count": corpus_provider_review_required_candidate_count,
        "corpus_provider_candidate_source_counts": dict(sorted(corpus_provider_candidate_sources.items())),
        "rating_count": rating_count,
        "rating_decision_counts": dict(sorted(rating_decision_counts.items())),
        "rating_error_count": rating_error_count,
        "pos_filter_status_counts": dict(sorted(filter_counts.items())),
        "background_source_reports": background_sources,
        "source_latency_class_counts": dict(sorted(source_latency_class_counts.items())),
        "source_quality": source_quality_summary_payload(case_reports),
        "timings": summarize_timings(timings),
    }


def source_quality_summary_payload(case_reports: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return aggregate quality/timing counters by source label."""

    numeric_keys = (
        "scored_candidates",
        "accepted_candidates",
        "pos_rejected_candidates",
        "term_missing_candidates",
        "duplicate_candidates",
        "post_background_duplicate_candidates",
        "query_timeouts",
        "cache_hits",
        "cache_misses",
        "errors",
        "pos_filter_errors",
        "pos_filter_fallbacks",
    )
    by_source: dict[str, dict[str, Any]] = {}
    status_counts: dict[str, Counter[str]] = {}
    for case in case_reports:
        for source in case.get("sources") or []:
            label = str(source.get("source") or "unknown")
            row = by_source.setdefault(
                label,
                {
                    "source_type": str(source.get("source_type") or ""),
                    "latency_class": str(source.get("latency_class") or ""),
                    "reports": 0,
                    "missing_reports": 0,
                    "skipped_reports": 0,
                    "background_reports": 0,
                    "seconds_total": 0.0,
                },
            )
            row["reports"] += 1
            row["missing_reports"] += int(bool(source.get("missing")))
            row["skipped_reports"] += int(bool(source.get("skipped")))
            row["background_reports"] += int(bool(source.get("background")))
            row["seconds_total"] = round(float(row["seconds_total"]) + float(source.get("seconds") or 0.0), 6)
            for key in numeric_keys:
                row[key] = int(row.get(key, 0)) + int(source.get(key) or 0)
            status_counts.setdefault(label, Counter()).update(source.get("pos_filter_status_counts") or {})

    for label, row in by_source.items():
        reports = int(row.get("reports") or 0)
        row["seconds_mean"] = round(float(row.get("seconds_total") or 0.0) / reports, 6) if reports else 0.0
        row["pos_filter_status_counts"] = dict(sorted(status_counts.get(label, Counter()).items()))
    return dict(sorted(by_source.items()))


def acceptance_gates_payload(args: argparse.Namespace, summary: dict[str, Any]) -> dict[str, Any]:
    """Return benchmark acceptance-gate checks without mutating the report."""

    checks: list[dict[str, Any]] = []

    def add_check(name: str, passed: bool, actual: Any, threshold: Any, enabled: bool = True) -> None:
        checks.append(
            {
                "name": name,
                "enabled": enabled,
                "passed": bool(passed) if enabled else True,
                "actual": actual,
                "threshold": threshold,
            }
        )

    add_check(
        "false_active_labeled_rejects",
        int(summary.get("false_active_labeled_rejects") or 0) <= args.max_false_active,
        summary.get("false_active_labeled_rejects"),
        args.max_false_active,
    )
    add_check(
        "suspended_unresolved_rate",
        float(summary.get("suspended_unresolved_rate") or 0.0) <= args.max_suspended_unresolved_rate,
        summary.get("suspended_unresolved_rate"),
        args.max_suspended_unresolved_rate,
    )
    add_check(
        "query_timeout_reports",
        args.max_query_timeout_reports < 0
        or int(summary.get("query_timeout_reports") or 0) <= args.max_query_timeout_reports,
        summary.get("query_timeout_reports"),
        args.max_query_timeout_reports,
        enabled=args.max_query_timeout_reports >= 0,
    )
    active_labeled_accuracy = summary.get("active_labeled_accuracy")
    add_check(
        "active_labeled_accuracy",
        active_labeled_accuracy is None or float(active_labeled_accuracy) >= args.min_active_labeled_accuracy,
        active_labeled_accuracy,
        args.min_active_labeled_accuracy,
    )
    add_check(
        "drop_candidates_without_approval",
        int(summary.get("drop_candidates_without_approval") or 0) <= args.max_drop_candidates_without_approval,
        summary.get("drop_candidates_without_approval"),
        args.max_drop_candidates_without_approval,
    )
    add_check(
        "drop_decision_rate",
        float(summary.get("drop_decision_rate") or 0.0) <= args.max_drop_decision_rate,
        summary.get("drop_decision_rate"),
        args.max_drop_decision_rate,
    )
    add_check(
        "case_timeouts",
        args.max_case_timeouts < 0 or int(summary.get("case_timeouts") or 0) <= args.max_case_timeouts,
        summary.get("case_timeouts"),
        args.max_case_timeouts,
        enabled=args.max_case_timeouts >= 0,
    )
    add_check(
        "fallback_error_count",
        args.max_fallback_error_count < 0
        or int(summary.get("fallback_error_count") or 0) <= args.max_fallback_error_count,
        summary.get("fallback_error_count"),
        args.max_fallback_error_count,
        enabled=args.max_fallback_error_count >= 0,
    )
    add_check(
        "split_family_created_rate",
        float(summary.get("split_family_created_rate") or 0.0) >= args.min_split_family_created_rate,
        summary.get("split_family_created_rate"),
        args.min_split_family_created_rate,
    )
    fallback_attempt_count = int(summary.get("fallback_attempt_count") or 0)
    fallback_selected_rate = (
        int(summary.get("fallback_selected_count") or 0) / fallback_attempt_count
        if fallback_attempt_count
        else None
    )
    add_check(
        "fallback_selected_rate",
        fallback_selected_rate is None or fallback_selected_rate >= args.min_fallback_selected_rate,
        fallback_selected_rate,
        args.min_fallback_selected_rate,
    )
    failed_checks = [check for check in checks if check["enabled"] and not check["passed"]]
    return {
        "enforced": bool(args.enforce_acceptance_gates),
        "passed": not failed_checks,
        "failure_count": len(failed_checks),
        "failed_checks": failed_checks,
        "checks": checks,
    }


def summarize_timings(timings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_stage: dict[str, list[float]] = {}
    for item in timings:
        by_stage.setdefault(str(item.get("stage") or ""), []).append(float(item.get("seconds") or 0.0))
    return [
        {
            "stage": stage,
            "count": len(values),
            "total": round(sum(values), 6),
            "mean": round(sum(values) / len(values), 6),
            "p50": round(percentile(values, 0.50), 6),
            "p95": round(percentile(values, 0.95), 6),
            "max": round(max(values), 6),
        }
        for stage, values in sorted(by_stage.items())
        if values
    ]


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    index = (len(ordered) - 1) * fraction
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    weight = index - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def deadline_from_now(seconds: float) -> float:
    """Return a monotonic deadline, or 0 when disabled."""

    return time.monotonic() + seconds if seconds > 0 else 0.0


def deadline_exceeded(deadline: float) -> bool:
    """Return whether a monotonic deadline has passed."""

    return bool(deadline and time.monotonic() >= deadline)


def increment_counter_key(counter: dict[str, int], key: str) -> None:
    """Increment a JSON-serializable counter dict."""

    counter[key] = int(counter.get(key, 0)) + 1


def merge_counter_dict(target: dict[str, int], source: dict[str, int]) -> None:
    """Merge one JSON-serializable counter dict into another."""

    for key, value in source.items():
        target[key] = int(target.get(key, 0)) + int(value)


def candidate_source_summary_key(candidate: dict[str, Any]) -> str:
    """Return a stable source key for active/gated benchmark outcome counters."""

    example_source = str(candidate.get("example_source") or "")
    example_flag = str(candidate.get("example_flag") or "")
    source = str(candidate.get("source") or "")
    if example_source and example_flag:
        return f"{example_source}:{example_flag}"
    if example_source:
        return example_source
    return source or "none"


def format_markdown(report: dict[str, Any]) -> str:
    summary = report.get("summary") or {}
    environment = report.get("environment") or {}
    acceptance_gates = report.get("acceptance_gates") or {}
    pos_filter = environment.get("pos_filter") or {}
    lines = [
        "# Sense Split Pipeline Benchmark",
        "",
        f"schema: `{report.get('schema_version', '')}`",
        f"case_runs: {summary.get('case_runs', 0)}",
        f"elapsed_seconds: {summary.get('elapsed_seconds', 0)}",
        f"case_timeouts: {summary.get('case_timeouts', 0)}",
        f"missing_source_reports: {summary.get('missing_source_reports', 0)}",
        f"skipped_source_reports: {summary.get('skipped_source_reports', 0)}",
        f"term_error_reports: {summary.get('term_error_reports', 0)}",
        f"query_timeout_reports: {summary.get('query_timeout_reports', 0)}",
        f"split_family_created_rate: {format_accuracy(summary.get('split_family_created_rate'))}",
        f"sense_write_outcomes: {summary.get('sense_write_outcomes', 0)}",
        f"active_sense_outcomes: {summary.get('active_sense_outcomes', 0)}",
        f"suspended_unresolved_outcomes: {summary.get('suspended_unresolved_outcomes', 0)}",
        f"queued_replacement_outcomes: {summary.get('queued_replacement_outcomes', 0)}",
        f"suspended_unresolved_rate: {format_accuracy(summary.get('suspended_unresolved_rate'))}",
        f"queue_required_outcomes: {summary.get('queue_required_outcomes', 0)}",
        f"mandatory_user_action_required: {summary.get('mandatory_user_action_required', 0)}",
        f"active_corpus_gate_blocked: {summary.get('active_corpus_gate_blocked', 0)}",
        f"false_active_labeled_rejects: {summary.get('false_active_labeled_rejects', 0)}",
        f"active_labeled_accuracy: {format_accuracy(summary.get('active_labeled_accuracy'))}",
        f"fallback_attempt_count: {summary.get('fallback_attempt_count', 0)}",
        f"fallback_selected_count: {summary.get('fallback_selected_count', 0)}",
        f"fallback_error_count: {summary.get('fallback_error_count', 0)}",
        f"keep_or_review_decisions: {summary.get('keep_or_review_decisions', 0)}",
        f"drop_decisions: {summary.get('drop_decisions', 0)}",
        f"drop_decision_rate: {format_accuracy(summary.get('drop_decision_rate'))}",
        f"rating_count: {summary.get('rating_count', 0)}",
        f"rating_error_count: {summary.get('rating_error_count', 0)}",
        f"split_count_accuracy: {format_accuracy(summary.get('split_count_accuracy'))}",
        f"rating_labeled_candidates: {summary.get('rating_labeled_candidates', 0)}",
        f"rating_correct: {summary.get('rating_correct', 0)}",
        f"rating_accuracy: {format_accuracy(summary.get('rating_accuracy'))}",
        f"background_source_reports: {summary.get('background_source_reports', 0)}",
        f"corpus_provider_candidates: {summary.get('corpus_provider_candidate_count', 0)}",
        f"corpus_provider_retained_candidates: {summary.get('corpus_provider_retained_candidate_count', 0)}",
        f"corpus_provider_review_required: {summary.get('corpus_provider_review_required_candidate_count', 0)}",
        "",
        "## Environment",
        "",
        f"- python: `{environment.get('python', '')}`",
        f"- platform: `{environment.get('platform', '')}`",
        f"- data_dir: `{environment.get('data_dir', '')}`",
        f"- rater_provider: `{environment.get('rater_provider', '')}`",
        f"- fallback_provider: `{environment.get('fallback_provider', '')}`",
        f"- fallback_base_url: `{environment.get('fallback_base_url', '')}`",
        f"- sqlite_immutable: {environment.get('sqlite_immutable', False)}",
        (
            "- pos_filter: "
            f"requested=`{pos_filter.get('requested', '')}` "
            f"effective=`{pos_filter.get('effective', '')}` "
            f"hanlp_available={pos_filter.get('hanlp_available', False)} "
            f"fallback_on_error={pos_filter.get('fallback_on_error', False)} "
            f"load_seconds={pos_filter.get('load_seconds', 0)}"
        ),
        "",
        "## Acceptance Gates",
        "",
        f"passed: {acceptance_gates.get('passed', True)}",
        f"enforced: {acceptance_gates.get('enforced', False)}",
        f"failure_count: {acceptance_gates.get('failure_count', 0)}",
        "",
        "| gate | enabled | passed | actual | threshold |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for check in acceptance_gates.get("checks") or []:
        lines.append(
            f"| {check.get('name', '')} | {check.get('enabled', False)} | {check.get('passed', False)} | "
            f"{check.get('actual')} | {check.get('threshold')} |"
        )
    failed_checks = acceptance_gates.get("failed_checks") or []
    if failed_checks:
        lines.extend(["", "failed checks:", ""])
        for check in failed_checks:
            lines.append(
                f"- {check.get('name', '')}: actual={check.get('actual')} threshold={check.get('threshold')}"
            )
    lines.extend(
        [
            "",
            "## Sources",
            "",
            "| source | type | latency | exists | size_mb | searcher | path |",
            "| --- | --- | --- | ---: | ---: | --- | --- |",
        ]
    )
    for source in report.get("sources") or []:
        lines.append(
            f"| {source.get('label', '')} | {source.get('source_type', '')} | "
            f"{source.get('latency_class', '')} | {source.get('exists', False)} | "
            f"{source.get('size_mb', 0)} | "
            f"{source.get('searcher', '')} | `{source.get('index_path', '')}` |"
        )
    lines.extend(
        [
            "",
            "## Source Quality",
            "",
            "latency class reports:",
            "",
            "```json",
            json.dumps(summary.get("source_latency_class_counts") or {}, ensure_ascii=False, indent=2),
            "```",
            "source quality:",
            "",
            "```json",
            json.dumps(summary.get("source_quality") or {}, ensure_ascii=False, indent=2),
            "```",
            "",
            "## Corpus Provider Probe",
            "",
            f"contract: `{CORPUS_PROVIDER_CONTRACT_VERSION}`",
            f"candidates: {summary.get('corpus_provider_candidate_count', 0)}",
            f"retained: {summary.get('corpus_provider_retained_candidate_count', 0)}",
            f"sync_candidates: {summary.get('corpus_provider_sync_candidate_count', 0)}",
            f"background_only_candidates: {summary.get('corpus_provider_background_only_candidate_count', 0)}",
            f"review_required_candidates: {summary.get('corpus_provider_review_required_candidate_count', 0)}",
            "candidate sources:",
            "",
            "```json",
            json.dumps(summary.get("corpus_provider_candidate_source_counts") or {}, ensure_ascii=False, indent=2),
            "```",
        ]
    )
    lines.extend(["", "## Timing", "", "| stage | count | total | mean | p50 | p95 | max |", "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"])
    for row in summary.get("timings") or []:
        lines.append(
            f"| {row.get('stage', '')} | {row.get('count', 0)} | {row.get('total', 0)} | "
            f"{row.get('mean', 0)} | {row.get('p50', 0)} | {row.get('p95', 0)} | {row.get('max', 0)} |"
        )
    lines.extend(
        [
            "",
            "## Write Outcomes",
            "",
            "```json",
            json.dumps(summary.get("write_outcome_counts") or {}, ensure_ascii=False, indent=2),
            "```",
            "active example sources:",
            "",
            "```json",
            json.dumps(summary.get("active_example_source_counts") or {}, ensure_ascii=False, indent=2),
            "```",
            "active corpus gate blocked sources:",
            "",
            "```json",
            json.dumps(summary.get("active_corpus_gate_blocked_source_counts") or {}, ensure_ascii=False, indent=2),
            "```",
            "active corpus gate statuses:",
            "",
            "```json",
            json.dumps(summary.get("active_corpus_gate_status_counts") or {}, ensure_ascii=False, indent=2),
            "```",
        ]
    )
    lines.extend(
        [
            "",
            "## Fallback Generation",
            "",
            "generation statuses:",
            "",
            "```json",
            json.dumps(summary.get("fallback_generation_status_counts") or {}, ensure_ascii=False, indent=2),
            "```",
            "judgement decisions:",
            "",
            "```json",
            json.dumps(summary.get("fallback_judgement_decision_counts") or {}, ensure_ascii=False, indent=2),
            "```",
        ]
    )
    lines.extend(["", "## Decisions", "", "```json", json.dumps(summary.get("decision_counts") or {}, ensure_ascii=False, indent=2), "```"])
    lines.extend(
        [
            "",
            "## Rating Decisions",
            "",
            "```json",
            json.dumps(summary.get("rating_decision_counts") or {}, ensure_ascii=False, indent=2),
            "```",
        ]
    )
    lines.extend(
        [
            "",
            "## POS Filter Status",
            "",
            "```json",
            json.dumps(summary.get("pos_filter_status_counts") or {}, ensure_ascii=False, indent=2),
            "```",
        ]
    )
    lines.extend(["", "## Cases", ""])
    for case_report in report.get("cases") or []:
        case = case_report.get("case") or {}
        accuracy = case_report.get("accuracy") or {}
        rating_summary = case_report.get("rating_summary") or {}
        fallback_summary = case_report.get("fallback_summary") or {}
        write_summary = case_report.get("write_outcome_summary") or {}
        write_accuracy = case_report.get("write_outcome_accuracy") or {}
        lines.append(f"### {case.get('id', '')} `{case.get('term', '')}`")
        lines.append("")
        lines.append(
            f"- split senses: expected={accuracy.get('expected_sense_count')} "
            f"actual={accuracy.get('actual_sense_count')} correct={accuracy.get('split_count_correct')}"
        )
        lines.append(
            f"- write outcomes: active={write_summary.get('active_sense_count', 0)} "
            f"suspended_unresolved={write_summary.get('suspended_unresolved_count', 0)} "
            f"queued_replacement={write_summary.get('queued_replacement_count', 0)} "
            f"queue={write_summary.get('queue_required_count', 0)} "
            f"user_action={write_summary.get('mandatory_user_action_required_count', 0)} "
            f"gate_blocked={write_summary.get('active_corpus_gate_blocked_count', 0)} "
            f"false_active_rejects={write_accuracy.get('false_active_labeled_rejects', 0)}"
        )
        if write_summary.get("write_outcome_counts"):
            lines.append(
                "- write outcome counts: "
                + json.dumps(write_summary.get("write_outcome_counts") or {}, ensure_ascii=False, sort_keys=True)
            )
        if fallback_summary.get("fallback_attempt_count"):
            lines.append(
                f"- fallbacks: attempts={fallback_summary.get('fallback_attempt_count', 0)} "
                f"selected={fallback_summary.get('fallback_selected_count', 0)} "
                f"errors={fallback_summary.get('fallback_error_count', 0)} "
                f"generation={json.dumps(fallback_summary.get('fallback_generation_status_counts') or {}, ensure_ascii=False, sort_keys=True)} "
                f"judgement={json.dumps(fallback_summary.get('fallback_judgement_decision_counts') or {}, ensure_ascii=False, sort_keys=True)}"
            )
        lines.append(
            f"- definition_source={case.get('definition_source', '')} "
            f"matched={case.get('definition_matched_term', '')} "
            f"lookup_seconds={case.get('definition_lookup_seconds', 0)}"
        )
        lines.append(
            f"- candidates={case_report.get('candidate_count', 0)} "
            f"ratings={rating_summary.get('rating_count', 0)} "
            f"rating_errors={rating_summary.get('rating_error_count', 0)} "
            f"rating_accuracy={format_accuracy(accuracy.get('rating_accuracy'))}"
        )
        provider_probe_summary = ((case_report.get("corpus_provider_probe") or {}).get("summary") or {})
        if provider_probe_summary:
            lines.append(
                f"- corpus provider probe: candidates={provider_probe_summary.get('candidate_count', 0)} "
                f"retained={provider_probe_summary.get('retained_candidate_count', 0)} "
                f"sync={provider_probe_summary.get('sync_candidate_count', 0)} "
                f"background_only={provider_probe_summary.get('background_only_candidate_count', 0)} "
                f"review_required={provider_probe_summary.get('review_required_candidate_count', 0)}"
            )
        lines.append(
            f"- labels={accuracy.get('rating_label_count', 0)} "
            f"rated_labels={accuracy.get('rated_labeled_candidates', 0)} "
            f"correct_labels={accuracy.get('rating_correct', 0)} "
            f"missing_labels={len(accuracy.get('missing_labeled_sentences') or [])}"
        )
        if rating_summary.get("rating_decision_counts"):
            lines.append(
                "- rating decisions: "
                + json.dumps(rating_summary.get("rating_decision_counts") or {}, ensure_ascii=False, sort_keys=True)
            )
        for rating_report in case_report.get("ratings") or []:
            rating_accuracy = rating_report.get("accuracy") or {}
            if not rating_accuracy.get("labeled"):
                continue
            rating = rating_report.get("rating") or {}
            outcome = "correct" if rating_accuracy.get("correct") else "wrong"
            lines.append(
                f"- labeled rating {outcome}: candidate={rating_report.get('candidate_index')} "
                f"expected={rating_accuracy.get('expected_decision')} "
                f"sense={rating_accuracy.get('expected_sense_index')} "
                f"got={rating.get('decision')} "
                f"best={rating.get('best_sense_index')} "
                f"matched={rating.get('matched_sense_indices') or []}"
            )
        source_errors = [
            term
            for source in case_report.get("sources") or []
            for term in source.get("terms") or []
            if term.get("error")
        ]
        if source_errors:
            lines.append(f"- source term errors: {len(source_errors)}")
        query_timeouts = sum(int(source.get("query_timeouts") or 0) for source in case_report.get("sources") or [])
        if query_timeouts:
            lines.append(f"- source query timeouts: {query_timeouts}")
        if case_report.get("case_timeout_reached"):
            lines.append("- case timeout reached before all configured work completed")
        for decision in case_report.get("decisions") or []:
            lines.append(
                f"- sense {decision.get('sense_index')}: {decision.get('decision')} - "
                f"{decision.get('definition', '')}"
            )
        for outcome in case_report.get("write_outcomes") or []:
            gate = outcome.get("active_corpus_gate") or {}
            gate_status = gate.get("status") or "-"
            preview = outcome.get("write_preview") or {}
            lines.append(
                f"- write sense {outcome.get('sense_index')}: {outcome.get('outcome')} - "
                f"{outcome.get('definition', '')} (gate={gate_status} "
                f"source={preview.get('example_source', '')}:{preview.get('example_flag', '')} "
                f"queue={preview.get('replacement_queue_required', False)})"
            )
        for fallback in case_report.get("fallbacks") or []:
            selected = fallback.get("selected_candidate") or {}
            judgement = fallback.get("judgement") or {}
            lines.append(
                f"- fallback sense {fallback.get('sense_index')}: "
                f"generation={(fallback.get('generation') or {}).get('status')} "
                f"judgement={judgement.get('row_decision') or judgement.get('status')} "
                f"selected={bool(selected)}"
            )
        missing = accuracy.get("missing_labeled_sentences") or []
        if missing:
            lines.append(f"- missing labeled sentences: {len(missing)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def format_accuracy(value: Any) -> str:
    if value is None:
        return "unlabeled"
    return f"{float(value) * 100:.1f}%"


def timing(stage: str, started: float, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "stage": stage,
        "seconds": round(time.perf_counter() - started, 6),
        "metadata": metadata or {},
    }


def case_payload(case: BenchmarkCase) -> dict[str, Any]:
    return {
        "id": case.case_id,
        "term": case.term,
        "traditional": case.traditional,
        "simplified": case.simplified,
        "pos": case.pos,
        "pinyin": case.pinyin,
        "definitions": list(case.definitions),
        "definition_source": case.definition_source,
        "definition_matched_term": case.definition_matched_term,
        "definition_lookup_seconds": case.definition_lookup_seconds,
        "expected_sense_count": case.expected_sense_count,
        "search_cues": list(case.search_cues),
        "label_count": len(case.labels),
    }


def split_payload(case: BenchmarkCase, senses: tuple[DefinitionSense, ...]) -> dict[str, Any]:
    return {
        "expected_sense_count": case.expected_sense_count,
        "actual_sense_count": len(senses),
        "senses": [
            {
                "sense_index": sense.sense_index,
                "definition": sense.definition,
            }
            for sense in senses
        ],
    }


def candidate_payload(candidate: SenseExampleCandidate) -> dict[str, Any]:
    example_source, example_flag = example_field_metadata_for_candidate(candidate)
    return {
        "zh": candidate.zh,
        "en": candidate.en,
        "source": candidate.source,
        "corpus_group": candidate.corpus_group,
        "lookup_term": candidate.lookup_term,
        "score": round(float(candidate.score), 3),
        "rank_score": round(float(candidate.rank_score), 3),
        "affinity_score": round(float(candidate.affinity_score), 3),
        "affinity_reason": candidate.affinity_reason,
        "has_definition_affinity": candidate.has_definition_affinity,
        "reason": candidate.reason,
        "ref": candidate.ref,
        "example_source": example_source,
        "example_flag": example_flag,
    }


def example_field_metadata_for_candidate(candidate: SenseExampleCandidate) -> tuple[str, str]:
    """Return projected ExampleSource/ExampleFlag values for a benchmark candidate."""

    source = str(candidate.source or "")
    corpus_group = str(candidate.corpus_group or "")
    if source == LLM_GENERATED_EXAMPLE_SOURCE or corpus_group == LLM_GENERATED_EXAMPLE_SOURCE:
        return LLM_GENERATED_EXAMPLE_SOURCE, LLM_GENERATED_EXAMPLE_FLAG
    return anki_example_field_metadata(source=source or corpus_group, flag=source)


def choices_payload(choices: tuple[Any, ...]) -> list[dict[str, Any]]:
    rows = []
    for choice in choices:
        chosen = choice.chosen if choice else None
        rows.append(
            {
                "sense_index": choice.sense_index,
                "chosen": candidate_payload(chosen) if isinstance(chosen, SenseExampleCandidate) else None,
                "score": choice.score,
                "affinity_score": choice.affinity_score,
                "reason": choice.reason,
                "candidate_count": len(choice.candidates),
                "candidates": [candidate_payload(candidate) for candidate in choice.candidates],
            }
        )
    return rows


def decisions_payload(decisions: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [
        {
            "sense_index": decision.sense.sense_index,
            "definition": decision.sense.definition,
            "decision": decision.decision,
            "reasons": list(decision.reasons),
        }
        for decision in decisions
    ]


def contextual_rating_payload(rating: ContextualSenseRating) -> dict[str, Any]:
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


def normalize_sentence(value: str) -> str:
    return " ".join(str(value).split())


def label_for_sentence(labels: tuple[ExampleLabel, ...], sentence: str) -> ExampleLabel | None:
    normalized = normalize_sentence(sentence)
    for label in labels:
        if normalize_sentence(label.zh) == normalized:
            return label
    return None


def is_int_like(value: Any) -> bool:
    try:
        int(value)
    except (TypeError, ValueError):
        return False
    return True


def int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
