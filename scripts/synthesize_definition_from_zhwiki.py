"""Synthesize a reviewable definition from local zhwiki example evidence.

This is a diagnostic/example script. It does not write Anki notes. It gathers
exact local zhwiki sentences for a target term and asks a local LLM to synthesize
a cautious English definition from that evidence only.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import requests

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    DEFAULT_SENSE_FALLBACK_MODEL,
    DEFAULT_SENSE_FALLBACK_NUM_PREDICT,
    DEFAULT_SENSE_FALLBACK_SEED,
    DEFAULT_SENSE_FALLBACK_TEMPERATURE,
    DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS,
    DEFAULT_SENSE_FALLBACK_TOP_K,
    DEFAULT_SENSE_FALLBACK_TOP_P,
)
from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.languages.chinese.script import lookup_variants

DEFAULT_TERM = "\u721b\u5c3e\u5a03"
DEFAULT_POS = "Noun"
DEFAULT_PROMPT_VERSION = "v1-zhwiki-evidence-definition-synthesis"


@dataclass(frozen=True)
class ZhwikiEvidenceSentence:
    """One local zhwiki sentence that contains a target variant."""

    index: int
    lookup_term: str
    zh: str
    translation: str
    source: str
    ref: str
    score: float


@dataclass(frozen=True)
class DefinitionSynthesis:
    """Normalized model result for one evidence-backed definition attempt."""

    decision: str
    definition_en: str
    part_of_speech: str
    register: str
    confidence: float
    evidence_sentence_indices: tuple[int, ...]
    useful_example_indices: tuple[int, ...]
    search_cues: tuple[str, ...]
    reason: str
    raw_response: str = ""


def main() -> int:
    """Run the zhwiki evidence definition synthesis diagnostic."""

    args = parse_args(load_app_config().corpus.zhwiki_index_path)
    started = time.perf_counter()
    evidence = collect_zhwiki_evidence(
        term=args.term,
        index_path=Path(args.zhwiki_index),
        max_examples=args.max_examples,
        search_settings=CorpusSearchSettings(
            candidate_limit=max(1, args.candidate_limit),
            query_timeout_seconds=max(0.0, args.query_timeout),
            parallelism=1,
            debug=False,
        ),
    )
    prompt_payload = build_prompt_payload(args, evidence)
    report: dict[str, Any] = {
        "schema_version": DEFAULT_PROMPT_VERSION,
        "term": args.term,
        "variants": lookup_variants(args.term),
        "expected_part_of_speech": args.pos,
        "zhwiki_index": str(Path(args.zhwiki_index)),
        "evidence": [asdict(item) for item in evidence],
        "evidence_count": len(evidence),
        "dry_run": bool(args.dry_run),
        "prompt": {
            "system": synthesis_system_prompt(),
            "user": synthesis_user_prompt(prompt_payload),
        },
    }

    if evidence and not args.dry_run:
        with requests.Session() as session:
            raw_response = call_ollama(
                args,
                prompt_payload,
                RequestsHttpClient(session),
            )
        report["synthesis"] = asdict(normalize_synthesis(raw_response, evidence))
    elif not evidence:
        report["synthesis"] = {
            "decision": "reject",
            "definition_en": "",
            "part_of_speech": args.pos,
            "register": "unknown",
            "confidence": 0.0,
            "evidence_sentence_indices": [],
            "useful_example_indices": [],
            "search_cues": lookup_variants(args.term),
            "reason": "No exact zhwiki evidence sentences were found.",
            "raw_response": "",
        }

    report["elapsed_seconds"] = round(time.perf_counter() - started, 6)
    write_report(report, Path(args.json) if args.json else None)
    print_summary(report)
    return 0 if evidence else 1


def parse_args(
    zhwiki_index_path: Path,
    argv: list[str] | None = None,
) -> argparse.Namespace:
    """Return command-line arguments."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("term", nargs="?", default=DEFAULT_TERM, help="Target Mandarin word.")
    parser.add_argument("--pos", default=DEFAULT_POS, help="Expected part of speech. Defaults to Noun.")
    parser.add_argument(
        "--zhwiki-index",
        default=str(zhwiki_index_path),
        help="Path to local zhwiki_index.sqlite3.",
    )
    parser.add_argument("--max-examples", type=int, default=8)
    parser.add_argument("--candidate-limit", type=int, default=50)
    parser.add_argument("--query-timeout", type=float, default=5.0)
    parser.add_argument("--dry-run", action="store_true", help="Only print evidence and prompt; do not call Ollama.")
    parser.add_argument("--json", help="Optional output JSON path.")
    parser.add_argument("--model", default=os.getenv("SENSE_FALLBACK_OLLAMA_MODEL", DEFAULT_SENSE_FALLBACK_MODEL))
    parser.add_argument("--ollama-base-url", default=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))
    parser.add_argument("--timeout", type=int, default=DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS)
    parser.add_argument("--temperature", type=float, default=DEFAULT_SENSE_FALLBACK_TEMPERATURE)
    parser.add_argument("--top-p", type=float, default=DEFAULT_SENSE_FALLBACK_TOP_P)
    parser.add_argument("--top-k", type=int, default=DEFAULT_SENSE_FALLBACK_TOP_K)
    parser.add_argument("--seed", type=int, default=DEFAULT_SENSE_FALLBACK_SEED)
    parser.add_argument("--num-predict", type=int, default=DEFAULT_SENSE_FALLBACK_NUM_PREDICT)
    parser.add_argument("--thinking", action="store_true", help="Allow thinking for qwen3-style models.")
    return parser.parse_args(argv)


def collect_zhwiki_evidence(
    *,
    term: str,
    index_path: Path,
    max_examples: int,
    search_settings: CorpusSearchSettings,
) -> tuple[ZhwikiEvidenceSentence, ...]:
    """Return deduped local zhwiki examples for the term's script variants."""

    if not index_path.exists():
        raise FileNotFoundError(f"zhwiki index not found: {index_path}")
    searcher = ChineseOnlyIndexedCorpusSearcher(index_path, search_settings)
    seen: set[str] = set()
    results: list[ZhwikiEvidenceSentence] = []
    for lookup_term in lookup_variants(term):
        matches = searcher.search(
            lookup_term,
            limit=max_examples,
        )
        for match in matches:
            text = " ".join(match.zh.split())
            if not text or text in seen:
                continue
            seen.add(text)
            results.append(
                ZhwikiEvidenceSentence(
                    index=len(results) + 1,
                    lookup_term=lookup_term,
                    zh=text,
                    translation=" ".join(match.en.split()),
                    source=match.source or "zhwiki",
                    ref=match.example.ref or "",
                    score=round(float(match.score), 3),
                )
            )
            if len(results) >= max_examples:
                return tuple(results)
    return tuple(results)


def build_prompt_payload(args: argparse.Namespace, evidence: tuple[ZhwikiEvidenceSentence, ...]) -> dict[str, Any]:
    """Return the evidence payload given to the model."""

    variants = lookup_variants(args.term)
    return {
        "prompt_version": DEFAULT_PROMPT_VERSION,
        "target": {
            "term": args.term,
            "script_variants": variants,
            "expected_part_of_speech": args.pos,
        },
        "known_dictionary_status": {
            "kaikki": "not consulted by this script; expected upstream provider may record hit/miss",
            "moedict": "not consulted by this script; expected upstream provider may record hit/miss",
        },
        "evidence_policy": {
            "allowed_sources": ["local zhwiki exact-sentence evidence"],
            "forbidden": [
                "Do not infer the definition from individual characters alone.",
                "Do not claim a source that is not in evidence.",
                "Do not use your memory to add unsupported details.",
            ],
        },
        "zhwiki_sentences": [asdict(item) for item in evidence],
    }


def synthesis_system_prompt() -> str:
    """Return the evidence-only definition synthesis system prompt."""

    return (
        "You synthesize cautious English definitions for Mandarin vocabulary cards. "
        "Use only the supplied evidence. Treat new slang, proper names, and "
        "metalinguistic mentions conservatively. Return JSON only."
    )


def synthesis_user_prompt(payload: dict[str, Any]) -> str:
    """Return the evidence-only definition synthesis prompt."""

    return f"""
Target and evidence:
{json.dumps(payload, ensure_ascii=False, indent=2)}

Task:
Synthesize a concise English definition for the target term only if the local zhwiki
sentences support it. Prefer a review decision for recent slang or when the evidence
is mostly metalinguistic. Reject if the sentences only contain component words or do
not support a stable meaning.

Rules:
- Define the compound term, not its individual characters.
- Obey the expected part of speech when possible.
- Identify register when supported: modern, formal, technical, slang, idiom, literary, or unknown.
- Mark useful_example_indices only for sentences that naturally demonstrate usage.
- Metalinguistic sentences like "the term X means..." may support the definition but are weaker examples.
- Keep definition_en short enough for an Anki definition field.
- If the evidence is insufficient, set decision to reject and leave definition_en empty.

Return JSON:
{{
  "decision": "accept|review|reject",
  "definition_en": "concise English definition",
  "part_of_speech": "Noun",
  "register": "slang",
  "confidence": 0.0,
  "evidence_sentence_indices": [1],
  "useful_example_indices": [2],
  "search_cues": ["爛尾娃", "烂尾娃"],
  "reason": "short evidence-based reason"
}}
""".strip()


def call_ollama(
    args: argparse.Namespace,
    prompt_payload: dict[str, Any],
    http_client: ExternalHttpClient,
) -> str:
    """Call local Ollama and return the assistant JSON content."""

    client = ExternalHttpOllamaClient(args.ollama_base_url, http_client)
    return client.chat(
        operation="definition_synthesis_script",
        model=args.model,
        messages=[
            {"role": "system", "content": synthesis_system_prompt()},
            {
                "role": "user",
                "content": thinking_prefix(args.model, args.thinking) + synthesis_user_prompt(prompt_payload),
            },
        ],
        options={
            "temperature": args.temperature,
            "top_p": args.top_p,
            "top_k": args.top_k,
            "seed": args.seed,
            "num_predict": args.num_predict,
        },
        timeout_seconds=args.timeout,
        deadline_monotonic=None,
    )


def normalize_synthesis(response: str, evidence: tuple[ZhwikiEvidenceSentence, ...]) -> DefinitionSynthesis:
    """Parse and normalize the model response."""

    payload = json.loads(extract_json_object(response))
    evidence_indices = {item.index for item in evidence}
    decision = normalize_choice(payload.get("decision"), {"accept", "review", "reject"}, default="review")
    register = normalize_choice(
        payload.get("register"),
        {"modern", "formal", "technical", "slang", "idiom", "literary", "unknown"},
        default="unknown",
    )
    return DefinitionSynthesis(
        decision=decision,
        definition_en=str(payload.get("definition_en", "")).strip()[:500],
        part_of_speech=str(payload.get("part_of_speech", "")).strip()[:80],
        register=register,
        confidence=clamp_float(payload.get("confidence", 0.0)),
        evidence_sentence_indices=tuple(
            index for index in int_list(payload.get("evidence_sentence_indices")) if index in evidence_indices
        ),
        useful_example_indices=tuple(
            index for index in int_list(payload.get("useful_example_indices")) if index in evidence_indices
        ),
        search_cues=tuple(str(value).strip() for value in payload.get("search_cues", []) if str(value).strip())[:12],
        reason=str(payload.get("reason", "")).strip()[:700],
        raw_response=response,
    )


def thinking_prefix(model: str, thinking: bool) -> str:
    """Return a qwen3 no-thinking prefix unless thinking is explicitly enabled."""

    if thinking:
        return ""
    return "/no_think\n" if "qwen3" in model.casefold() else ""


def extract_json_object(text: str) -> str:
    """Return the first JSON object in a possibly wrapped model response."""

    cleaned = remove_think_blocks(text).strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end < start:
        raise ValueError("model response did not contain a JSON object")
    return cleaned[start : end + 1]


def remove_think_blocks(text: str) -> str:
    """Remove qwen-style think blocks from a model response."""

    while True:
        start = text.find("<think>")
        end = text.find("</think>")
        if start < 0 or end < start:
            return text
        text = text[:start] + text[end + len("</think>") :]


def normalize_choice(value: object, allowed: set[str], *, default: str) -> str:
    """Return a normalized enum value."""

    normalized = str(value or "").strip().casefold()
    return normalized if normalized in allowed else default


def clamp_float(value: object) -> float:
    """Return a 0..1 float."""

    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


def int_list(value: object) -> tuple[int, ...]:
    """Return integer list values from a JSON array-like field."""

    if not isinstance(value, list):
        return ()
    results: list[int] = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number not in results:
            results.append(number)
    return tuple(results)


def write_report(report: dict[str, Any], path: Path | None) -> None:
    """Print or write the full JSON report."""

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if path is None:
        print(text)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    print(f"wrote={path}")


def print_summary(report: dict[str, Any]) -> None:
    """Print a compact human-readable summary after the JSON path."""

    synthesis = report.get("synthesis") or {}
    print(
        "summary "
        f"term={report.get('term')} evidence={report.get('evidence_count')} "
        f"decision={synthesis.get('decision', '(dry-run)')} "
        f"confidence={synthesis.get('confidence', '')}"
    )
    definition = str(synthesis.get("definition_en") or "").strip()
    if definition:
        print(f"definition={definition}")
    useful = synthesis.get("useful_example_indices") or []
    if useful:
        print(f"useful_example_indices={useful}")


if __name__ == "__main__":
    raise SystemExit(main())
