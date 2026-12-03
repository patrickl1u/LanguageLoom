"""Configured Tatoeba sentence lookup with optional HanLP POS filtering."""

from __future__ import annotations

import re
import threading
import time
import warnings
from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.languages.chinese.script import cc_s2t, cc_t2s
from anki_builder_app.persistence.json_cache import LockedJsonCache
from .beginner_occurrences import beginner_occurrences, mask_beginner_occurrences, valid_separated_occurrence

warnings.filterwarnings(
    "ignore",
    message="The pynvml package is deprecated.*",
    category=FutureWarning,
)

DEFAULT_TATOEBA_URL = "https://api.tatoeba.org/v1/sentences"
DEFAULT_HANLP_MODEL = "OPEN_TOK_POS_NER_SRL_DEP_SDP_CON_ELECTRA_SMALL_ZH"
TATOEBA_PROVIDER_ID = "tatoeba"
TATOEBA_MANDARIN = "cmn"
BEGINNER_TATOEBA_POLICY = "chinese_beginner_forms_v4"
BEGINNER_TATOEBA_LIMIT = 20
_HANZI = re.compile(r"[\u3400-\u9fff]")

CTB_TO_CARD_POS: dict[str, set[str]] = {
    "Noun": {"NN", "NR", "NT"},
    "Verb": {"VV", "VC", "VE"},
    "Adj": {"JJ", "VA"},
    "Adv": {"AD"},
    "Prep": {"P"},
    "Num": {"CD", "OD"},
    "Classifier": {"M"},
}
POS_NORMALIZE = {
    "Name": "Noun",
    "Proper noun": "Noun",
    "Proper Noun": "Noun",
    "proper-noun": "Noun",
}


@dataclass(frozen=True)
class TatoebaCandidateBatch:
    candidates: list[dict[str, str]]
    complete: bool


def _deadline_remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _deadline_error()
    return remaining


def _deadline_error() -> ExternalCallError:
    return ExternalCallError(
        provider_id=TATOEBA_PROVIDER_ID, operation="sentence_lookup",
        kind=ExternalCallFailureKind.TIMEOUT,
        message="Tatoeba Beginner lookup budget exhausted", retryable=False,
    )


@contextmanager
def _within_deadline(lock: Any, deadline: float | None) -> Iterator[None]:
    remaining = _deadline_remaining(deadline)
    acquired = lock.acquire() if remaining is None else lock.acquire(timeout=remaining)
    if not acquired:
        raise _deadline_error()
    try:
        _deadline_remaining(deadline)
        yield
    finally:
        lock.release()


@dataclass(frozen=True)
class TatoebaSettings:
    """Runtime settings and cache paths for Tatoeba lookup."""

    result_cache_path: Path
    sentence_cache_path: Path
    api_url: str
    request_delay_seconds: float
    request_timeout_seconds: float
    max_sentences: int
    max_tag_attempts: int
    hanlp_model: str

    def __post_init__(self) -> None:
        if not self.api_url.strip():
            raise ValueError("Tatoeba api_url is required")
        if self.request_delay_seconds < 0:
            raise ValueError("Tatoeba request_delay_seconds must not be negative")
        if self.request_timeout_seconds <= 0:
            raise ValueError("Tatoeba request_timeout_seconds must be greater than zero")
        if self.max_sentences < 1 or self.max_tag_attempts < 1:
            raise ValueError("Tatoeba sentence and tag limits must be positive")
        if not self.hanlp_model.strip():
            raise ValueError("Tatoeba hanlp_model is required")


class TatoebaExampleSource:
    """Own Tatoeba transport, caches, rate limiting, and HanLP model state."""

    def __init__(self, settings: TatoebaSettings, http_client: ExternalHttpClient) -> None:
        self.settings = settings
        self._http_client = http_client
        self._result_cache = LockedJsonCache[dict[str, str] | None](
            settings.result_cache_path,
            normalize=_normalize_result_cache,
        )
        self._sentence_cache = LockedJsonCache[list[dict[str, str]]](
            settings.sentence_cache_path,
            normalize=_normalize_sentence_cache,
        )
        self._hanlp_pipeline: Any | bool | None = None
        self._last_request = 0.0
        self._hanlp_lock = threading.Lock()
        self._request_lock = threading.Lock()

    def fetch_best_example(
        self,
        term: str,
        card_pos: str,
        *,
        cache_scope: str,
        language_code: str,
    ) -> dict[str, str] | None:
        """Return the first sentence matching the requested card POS."""

        source_language = _require_language_code(language_code)
        key = result_cache_key(
            term,
            card_pos,
            cache_scope=cache_scope,
            language_code=source_language,
        )
        found, cached = self._result_cache.lookup(key)
        if found:
            print(f"  [tatoeba] cache hit for {term!r} ({card_pos})")
            return dict(cached) if cached is not None else None

        sentences = self.fetch_sentences(
            term,
            cache_scope=cache_scope,
            language_code=source_language,
        )
        if not sentences and source_language == TATOEBA_MANDARIN:
            simplified = cc_t2s.convert(term)
            if simplified != term:
                print(f"  [tatoeba] trying simplified form {simplified!r}")
                sentences = self.fetch_sentences(
                    simplified,
                    cache_scope=cache_scope,
                    language_code=source_language,
                )
                for sentence in sentences:
                    sentence["text"] = cc_s2t.convert(sentence["text"])

        if not sentences:
            print(f"  [tatoeba] no sentences found for {term!r}")
            self._store_result(key, None)
            return None

        print(f"  [tatoeba] found {len(sentences)} sentences for {term!r}")
        expected_ctb = card_pos_to_ctb(card_pos) if source_language == TATOEBA_MANDARIN else set()
        result: dict[str, str] | None
        if not expected_ctb or self._get_hanlp() is None:
            result = sentences[0]
        else:
            result = self._matching_pos_sentence(sentences, term, card_pos, expected_ctb)
        if result is None:
            self._store_result(key, None)
            return None

        self._store_result(key, result)
        return dict(result)

    def fetch_beginner_candidates(
        self, term: str, card_pos: str, *, cache_scope: str,
        preserve_script_distinctions: bool, deadline_monotonic: float,
    ) -> TatoebaCandidateBatch:
        """Return completed or validated partial results; cache only completion."""
        _deadline_remaining(deadline_monotonic)
        cleaned = term.strip()
        if not cleaned:
            return TatoebaCandidateBatch([], True)
        key = result_cache_key(
            cleaned, card_pos, cache_scope=cache_scope, language_code=TATOEBA_MANDARIN,
        ) + self._beginner_cache_suffix(preserve_script_distinctions)
        found, cached = self._sentence_cache.lookup(key)
        if found:
            return TatoebaCandidateBatch(_copy_sentence_results(cached or []), True)
        sentences = self.fetch_beginner_sentences(
            cleaned, cache_scope=cache_scope, preserve_script_distinctions=preserve_script_distinctions,
            deadline_monotonic=deadline_monotonic,
        )
        simplified = cc_t2s.convert(cleaned)
        if not sentences and simplified != cleaned:
            sentences = self.fetch_beginner_sentences(
                simplified, cache_scope=cache_scope, preserve_script_distinctions=preserve_script_distinctions,
                deadline_monotonic=deadline_monotonic,
            )
        window = sentences[: min(BEGINNER_TATOEBA_LIMIT, self.settings.max_sentences)]
        expected = card_pos_to_ctb(card_pos)
        matches: list[dict[str, str]] = []
        try:
            _deadline_remaining(deadline_monotonic)
            pipeline = self._get_hanlp(deadline_monotonic=deadline_monotonic) if window and expected else None
            for sentence in window:
                _deadline_remaining(deadline_monotonic)
                if not expected or pipeline is None:
                    if simplified in cc_t2s.convert(sentence["text"]):
                        matches.append(sentence)
                    continue
                tagged = self.pos_tag_sentence(sentence["text"], deadline_monotonic=deadline_monotonic)
                normalized = [(cc_t2s.convert(token), tag) for token, tag in tagged]
                text = cc_t2s.convert(sentence["text"])
                occurrences = beginner_occurrences(text, (simplified,))
                if token_pos_in_sentence(normalized, simplified) in expected or (
                    "VV" in expected and valid_separated_occurrence(text, occurrences, normalized)
                ):
                    matches.append(sentence)
            _deadline_remaining(deadline_monotonic)
        except ExternalCallError as exc:
            if exc.kind is not ExternalCallFailureKind.TIMEOUT:
                raise
            return TatoebaCandidateBatch(_copy_sentence_results(matches), False)
        self._store_sentences(key, matches)
        return TatoebaCandidateBatch(_copy_sentence_results(matches), True)

    def fetch_beginner_sentences(
        self, term: str, *, cache_scope: str, preserve_script_distinctions: bool,
        deadline_monotonic: float,
    ) -> list[dict[str, str]]:
        """Recover short and script-equivalent candidates, retaining originals."""
        _deadline_remaining(deadline_monotonic)
        cleaned = term.strip()
        if not cleaned:
            return []
        key = sentence_cache_key(
            cleaned, cache_scope=cache_scope, language_code=TATOEBA_MANDARIN,
        ) + self._beginner_cache_suffix(preserve_script_distinctions)
        found, cached = self._sentence_cache.lookup(key)
        if found:
            return _copy_sentence_results(cached or [])
        data = self._tatoeba_get({
            "lang": TATOEBA_MANDARIN, "trans:lang": "eng", "q": cleaned,
            "limit": min(BEGINNER_TATOEBA_LIMIT, self.settings.max_sentences), "is_unapproved": "no", "sort": "relevance",
        }, deadline_monotonic=deadline_monotonic)
        results = _beginner_sentence_results(data, cleaned, min(BEGINNER_TATOEBA_LIMIT, self.settings.max_sentences), preserve_script_distinctions=preserve_script_distinctions)
        self._store_sentences(key, results)
        return _copy_sentence_results(results)

    def _beginner_cache_suffix(self, preserve_script_distinctions: bool) -> str:
        return (
            f"||selection_policy:{BEGINNER_TATOEBA_POLICY}||script_distinctions:{preserve_script_distinctions}"
            f"||limit:{self.settings.max_sentences}||tag_limit:{self.settings.max_tag_attempts}"
        )

    def prewarm_hanlp(self, probe_sentence: str) -> None:
        """Load and exercise the owned HanLP pipeline without provider I/O."""

        if not probe_sentence.strip():
            raise ValueError("the Tatoeba HanLP prewarm probe is required")
        if not self.pos_tag_sentence(probe_sentence):
            raise RuntimeError("the Tatoeba HanLP pipeline failed its startup probe")

    def fetch_sentences(
        self,
        term: str,
        *,
        cache_scope: str,
        language_code: str,
    ) -> list[dict[str, str]]:
        """Return cached or remote Tatoeba sentences containing a term."""

        cleaned = term.strip()
        if not cleaned:
            return []
        source_language = _require_language_code(language_code)
        key = sentence_cache_key(
            cleaned,
            cache_scope=cache_scope,
            language_code=source_language,
        )
        found, cached = self._sentence_cache.lookup(key)
        if found:
            print(f"  [tatoeba] sentence cache hit for {cleaned!r}")
            return _copy_sentence_results(cached or [])

        data = self._tatoeba_get(
            {
                "lang": source_language,
                "trans:lang": "eng",
                "q": cleaned,
                "limit": self.settings.max_sentences,
                "is_unapproved": "no",
                "sort": "relevance",
            }
        )

        results = _sentence_results(data, cleaned)
        self._store_sentences(key, results)
        return _copy_sentence_results(results)

    def pos_tag_sentence(self, sentence: str, *, deadline_monotonic: float | None = None) -> list[tuple[str, str]]:
        """Return HanLP token/POS pairs for a sentence."""

        pipeline = self._get_hanlp(deadline_monotonic=deadline_monotonic)
        _deadline_remaining(deadline_monotonic)
        if pipeline is None:
            return []
        try:
            result = pipeline([sentence], tasks=["tok", "pos"])
            return list(
                zip(
                    result["tok"][0],
                    result["pos"][0],
                    strict=False,
                )
            )
        except Exception as exc:
            print(f"  [hanlp] tagging failed: {exc}")
            return []

    def _matching_pos_sentence(
        self,
        sentences: list[dict[str, str]],
        term: str,
        card_pos: str,
        expected_ctb: set[str],
    ) -> dict[str, str] | None:
        for sentence in sentences[: self.settings.max_tag_attempts]:
            tagged = self.pos_tag_sentence(sentence["text"])
            if not tagged:
                continue
            actual_tag = token_pos_in_sentence(tagged, term)
            if actual_tag in expected_ctb:
                print(f"  [tatoeba] valid pos={actual_tag}: {sentence['text']}")
                return sentence
            print(f"  [tatoeba] pos={actual_tag} (want {expected_ctb}): {sentence['text'][:40]}")
        print(f"  [tatoeba] no POS match for {term!r} as {card_pos}, no result")
        return None

    def _get_hanlp(self, *, deadline_monotonic: float | None = None) -> Any | None:
        with _within_deadline(self._hanlp_lock, deadline_monotonic):
            if self._hanlp_pipeline is False:
                return None
            if self._hanlp_pipeline is not None:
                return self._hanlp_pipeline
            try:
                import hanlp

                print("Loading HanLP model (downloads on first run)...")
                self._hanlp_pipeline = hanlp.load(
                    getattr(hanlp.pretrained.mtl, self.settings.hanlp_model),
                    devices=-1,
                )
                print("HanLP model loaded.")
            except ImportError:
                print("  [hanlp] not installed: pip install hanlp")
                self._hanlp_pipeline = False
            except Exception as exc:
                print(f"  [hanlp] failed to load model: {exc}")
                self._hanlp_pipeline = False
            return self._hanlp_pipeline if self._hanlp_pipeline else None

    def _tatoeba_get(self, params: dict[str, object], *, deadline_monotonic: float | None = None) -> dict[str, Any]:
        with _within_deadline(self._request_lock, deadline_monotonic):
            elapsed = time.perf_counter() - self._last_request
            if elapsed < self.settings.request_delay_seconds:
                delay = self.settings.request_delay_seconds - elapsed
                remaining = _deadline_remaining(deadline_monotonic)
                if remaining is not None and delay >= remaining:
                    raise _deadline_error()
                time.sleep(delay)
            _deadline_remaining(deadline_monotonic)
            try:
                response = self._http_client.execute(
                    ExternalHttpRequest(
                        provider_id=TATOEBA_PROVIDER_ID,
                        operation="sentence_lookup",
                        method="GET",
                        url=self.settings.api_url,
                        timeout_seconds=self.settings.request_timeout_seconds,
                        deadline_monotonic=deadline_monotonic,
                        accepted_statuses=frozenset({200}),
                        params=params,
                    )
                )
            finally:
                self._last_request = time.perf_counter()
        try:
            payload = response.json()
        except ValueError as exc:
            raise ExternalCallError(
                provider_id=TATOEBA_PROVIDER_ID,
                operation="sentence_lookup",
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message="Tatoeba sentence lookup returned non-JSON output",
                retryable=False,
            ) from exc
        if not isinstance(payload, dict):
            raise ExternalCallError(
                provider_id=TATOEBA_PROVIDER_ID,
                operation="sentence_lookup",
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message="Tatoeba sentence lookup returned a non-object response",
                retryable=False,
            )
        return payload

    def _store_result(self, key: str, result: dict[str, str] | None) -> None:
        try:
            self._result_cache.put(
                key,
                dict(result) if result is not None else None,
            )
        except Exception as exc:
            print(f"  [tatoeba] cache write skipped: {exc}")

    def _store_sentences(
        self,
        key: str,
        results: list[dict[str, str]],
    ) -> None:
        try:
            self._sentence_cache.put(key, _copy_sentence_results(results))
        except Exception as exc:
            print(f"  [tatoeba] sentence cache write skipped: {exc}")


def card_pos_to_ctb(card_pos: str) -> set[str]:
    return CTB_TO_CARD_POS.get(POS_NORMALIZE.get(card_pos, card_pos), set())


def token_pos_in_sentence(tagged: list[tuple[str, str]], term: str) -> str | None:
    tokens = [token for token, _tag in tagged]
    tags = [tag for _token, tag in tagged]
    for index, token in enumerate(tokens):
        if token == term:
            return tags[index]
    for length in range(2, min(len(term) + 1, len(tokens) + 1)):
        for start in range(len(tokens) - length + 1):
            if "".join(tokens[start : start + length]) == term:
                return tags[start]
    for index, token in enumerate(tokens):
        if term in token and len(token) > len(term):
            return tags[index]
    return None


def result_cache_key(
    term: str,
    card_pos: str,
    *,
    cache_scope: str,
    language_code: str,
) -> str:
    return "||".join(
        (
            _require_cache_scope(cache_scope),
            "source:tatoeba",
            f"language:{_require_language_code(language_code)}",
            f"term:{term}",
            f"pos:{card_pos}",
        )
    )


def sentence_cache_key(term: str, *, cache_scope: str, language_code: str) -> str:
    return "||".join(
        (
            _require_cache_scope(cache_scope),
            "source:tatoeba_sentences",
            f"language:{_require_language_code(language_code)}",
            f"term:{term}",
        )
    )


def _require_cache_scope(cache_scope: str) -> str:
    value = cache_scope.strip()
    if not value:
        raise ValueError("Tatoeba cache_scope is required")
    return value


def _require_language_code(language_code: str) -> str:
    value = language_code.strip().casefold()
    if not value:
        raise ValueError("Tatoeba language_code is required")
    return value


def _sentence_results(data: dict[str, Any], term: str) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for item in data.get("data", []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if len(text) < 6 or term not in text:
            continue
        results.append({"text": text, "translation": _english_translation(item.get("translations", []))})
    return results


def _beginner_sentence_results(data: dict[str, Any], term: str, limit: int, *, preserve_script_distinctions: bool) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen: dict[str, int] = {}
    match_term = cc_t2s.convert(term)
    for item in data.get("data", [])[:limit]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        normalized = cc_t2s.convert(text)
        occurrences = beginner_occurrences(normalized, (match_term,))
        if not occurrences:
            continue
        if len(text) < 6 and (
            len(_HANZI.findall(normalized)) < 3
            or not _HANZI.search(mask_beginner_occurrences(normalized, occurrences))
        ):
            continue
        candidate = {"text": text, "translation": _beginner_english_translation(item.get("translations", []))}
        key = text if preserve_script_distinctions else normalized
        if key in seen:
            index = seen[key]
            if not results[index]["translation"] and candidate["translation"]:
                results[index] = candidate
        else:
            seen[key] = len(results)
            results.append(candidate)
    return results


def _beginner_english_translation(translations: object) -> str:
    """Prefer unflagged, direct English links without removing fallback pairs.

    Missing metadata is unknown, not approval. These source hints select among
    existing translations; they do not establish semantic correctness.
    """
    if not isinstance(translations, list):
        return ""
    best_text = ""
    best_priority: tuple[bool, bool] | None = None
    for candidate in translations:
        values = candidate if isinstance(candidate, list) else [candidate]
        for value in values:
            if not isinstance(value, dict) or value.get("lang") != "eng":
                continue
            text = value.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            priority = (
                value.get("is_unapproved") is True,
                value.get("is_direct") is not True,
            )
            if best_priority is None or priority < best_priority:
                best_text, best_priority = text.strip(), priority
    return best_text


def _english_translation(translations: object) -> str:
    if not isinstance(translations, list):
        return ""
    for candidate in translations:
        values = candidate if isinstance(candidate, list) else [candidate]
        for value in values:
            if isinstance(value, dict) and value.get("lang") == "eng":
                return str(value.get("text") or "").strip()
    return ""


def _normalize_result_cache(value: object) -> dict[str, dict[str, str] | None]:
    if not isinstance(value, dict):
        return {}
    return {
        key: None if item is None else {"text": str(item.get("text") or ""), "translation": str(item.get("translation") or "")}
        for key, item in value.items()
        if isinstance(key, str) and (item is None or isinstance(item, dict))
    }


def _normalize_sentence_cache(value: object) -> dict[str, list[dict[str, str]]]:
    if not isinstance(value, dict):
        return {}
    normalized: dict[str, list[dict[str, str]]] = {}
    for key, items in value.items():
        if isinstance(key, str) and isinstance(items, list):
            normalized[key] = [
                {"text": str(item.get("text") or ""), "translation": str(item.get("translation") or "")}
                for item in items
                if isinstance(item, dict)
            ]
    return normalized


def _copy_sentence_results(items: list[dict[str, str]]) -> list[dict[str, str]]:
    return [dict(item) for item in items]
