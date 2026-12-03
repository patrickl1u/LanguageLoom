"""Wiktionary usage-note fetch, cache, and parser."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
    external_call_failure_details,
)
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.languages.chinese.script import to_simplified
from anki_builder_app.persistence.json_cache import LockedJsonCache


HEADING_RE = re.compile(r"^(?P<marks>={2,})\s*(?P<title>[^=\n]+?)\s*(?P=marks)\s*$", re.MULTILINE)
WIKTIONARY_API_URL = "https://en.wiktionary.org/w/api.php"
WIKTIONARY_PROVIDER_ID = "wiktionary"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WiktionarySettings:
    """Wiktionary usage-note transport and cache settings."""

    cache_path: Path
    timeout_seconds: float
    user_agent: str

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("Wiktionary timeout_seconds must be positive")
        if not self.user_agent.strip():
            raise ValueError("Wiktionary user_agent is required")


class WiktionaryUsageNoteSource:
    """Fetch and cache Chinese Wiktionary usage notes."""

    def __init__(self, settings: WiktionarySettings, http_client: ExternalHttpClient) -> None:
        self.settings = settings
        self._http_client = http_client
        self._cache = LockedJsonCache[str](
            settings.cache_path,
            normalize=_normalize_cache,
        )

    def fetch_usage_notes(self, term: str) -> str:
        """Return Chinese Wiktionary usage notes for a term, if available."""

        found, cached = self._cache.lookup(term)
        if found:
            return cached or ""

        try:
            simplified = to_simplified(term)
        except RuntimeError:
            simplified = term
        candidates = list(dict.fromkeys([term, simplified]))
        had_failure = False
        for candidate in candidates:
            try:
                notes = self._fetch_candidate(candidate)
            except ExternalCallError as exc:
                had_failure = True
                logger.warning(
                    "Wiktionary usage-note lookup failed",
                    extra=external_call_failure_details(exc) | {"term": candidate},
                )
                continue
            if notes:
                self._cache.put(term, notes)
                return notes

        if had_failure:
            return ""
        self._cache.put(term, "")
        return ""

    def _fetch_candidate(self, term: str) -> str:
        response = self._http_client.execute(
            ExternalHttpRequest(
                provider_id=WIKTIONARY_PROVIDER_ID,
                operation="usage_note_lookup",
                method="GET",
                url=WIKTIONARY_API_URL,
                timeout_seconds=self.settings.timeout_seconds,
                accepted_statuses=frozenset({200, 404}),
                params={
                    "action": "parse",
                    "page": term,
                    "prop": "wikitext",
                    "format": "json",
                },
                headers={"User-Agent": self.settings.user_agent},
            )
        )
        if response.status_code == 404:
            return ""
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise TypeError("response root is not an object")
            parse_data = data.get("parse", {})
            wikitext_data = parse_data.get("wikitext", {}) if isinstance(parse_data, dict) else {}
            wikitext = wikitext_data.get("*", "") if isinstance(wikitext_data, dict) else ""
        except (TypeError, ValueError) as exc:
            raise ExternalCallError(
                provider_id=WIKTIONARY_PROVIDER_ID,
                operation="usage_note_lookup",
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message=f"Wiktionary returned invalid JSON for {term!r}",
                retryable=False,
            ) from exc
        return parse_usage_notes_from_wikitext(str(wikitext)) if wikitext else ""

def parse_usage_notes_from_wikitext(wikitext: str) -> str:
    """Extract plain usage-note text from a Wiktionary page wikitext blob."""
    notes = _parse_usage_notes_with_wikitextparser(wikitext)
    return notes or _parse_usage_notes_with_regex(wikitext)


def _normalize_cache(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


def _parse_usage_notes_with_wikitextparser(wikitext: str) -> str:
    """Extract usage notes using wikitextparser when it is installed."""
    try:
        import wikitextparser as wtp
    except ImportError:
        return ""

    parsed = wtp.parse(wikitext)
    chinese_wikitext = ""
    for section in parsed.sections:
        if (section.title or "").strip() == "Chinese":
            chinese_wikitext = section.string
            break
    if not chinese_wikitext:
        return ""

    chinese_parsed = wtp.parse(chinese_wikitext)
    notes_lines: list[str] = []
    for section in chinese_parsed.sections:
        if "usage" not in (section.title or "").strip().lower():
            continue
        notes_lines.extend(_clean_usage_note_lines(section.string))

    return " ".join(notes_lines).strip()


def _parse_usage_notes_with_regex(wikitext: str) -> str:
    """Extract usage notes with a lightweight heading scanner."""
    chinese_section = _section_for_heading(wikitext, "Chinese", 2)
    if not chinese_section:
        return ""
    notes_lines: list[str] = []
    for heading in _heading_matches(chinese_section):
        title = heading.group("title").strip().lower()
        if "usage" not in title:
            continue
        level = len(heading.group("marks"))
        section_text = _section_after_heading(chinese_section, heading, level)
        notes_lines.extend(_clean_usage_note_lines(section_text))
    return " ".join(notes_lines).strip()


def _section_for_heading(wikitext: str, title: str, level: int) -> str:
    """Return text for a heading until the next heading at the same or higher level."""
    for heading in _heading_matches(wikitext):
        if len(heading.group("marks")) != level:
            continue
        if heading.group("title").strip() != title:
            continue
        return _section_after_heading(wikitext, heading, level)
    return ""


def _section_after_heading(wikitext: str, heading: re.Match, level: int) -> str:
    """Return section body after heading until the next same-or-higher heading."""
    start = heading.end()
    end = len(wikitext)
    for next_heading in _heading_matches(wikitext, start):
        if len(next_heading.group("marks")) <= level:
            end = next_heading.start()
            break
    return wikitext[start:end]


def _heading_matches(wikitext: str, pos: int = 0) -> Iterator[re.Match[str]]:
    return HEADING_RE.finditer(wikitext, pos)


def _clean_usage_note_lines(text: str) -> list[str]:
    """Return displayable usage-note lines from one raw usage-note section."""
    text = re.sub(r"={2,}[^=]+={2,}\n?", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)

    def extract_zh_x(match: re.Match) -> str:
        parts = match.group(1).split("|")
        if len(parts) >= 2:
            return f'{parts[0].strip()} ("{parts[1].strip().strip(chr(34))}")'
        return parts[0].strip()

    text = re.sub(r"\{\{zh-x\|([^}]+)\}\}", extract_zh_x, text)
    text = re.sub(r"\{\{zh-l\|([^}|]+)(?:\|[^}]*)?\}\}", r"\1", text)
    text = re.sub(r"\{\{l\|zh\|([^}|]+)(?:\|[^}]*)?\}\}", r"\1", text)
    text = re.sub(r"\{\{l-self\|zh\|([^}|]+)(?:\|[^}]*)?\}\}", r"\1", text)
    text = re.sub(r"\{\{gl\|([^}|]+)(?:\|[^}]*)?\}\}", r"\1", text)
    text = re.sub(r"\{[^{}]+\}", "", text)
    while re.search(r"\{\{[^{}]*\}\}", text):
        text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"'{2,}", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\{\s*\}", "", text)
    text = re.sub(r"  +", " ", text).strip()
    return [line.strip().lstrip("*#:").strip() for line in text.splitlines() if line.strip()]
