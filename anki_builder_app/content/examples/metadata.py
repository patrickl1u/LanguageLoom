"""Example field metadata shared by add/edit/example providers."""

from __future__ import annotations

from anki_builder_app.content.llm.sense_fallback.models import (
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
)

EXAMPLE_SOURCE_TATOEBA = "tatoeba"
EXAMPLE_SOURCE_CORPUS = "corpus"
EXAMPLE_SOURCE_LLM_GENERATED_LEGACY = "llm_generated"

CORPUS_EXAMPLE_SOURCE_KEYS = frozenset(
    {
        "bwb",
        "general",
        "globalvoices",
        "guofeng",
        "leipzig",
        "literary",
        "mac",
        "mnbvc",
        "multiun",
        "news-commentary11",
        "opensubtitles",
        "opus",
        "ted2020",
        "unpc",
        "wmt",
        "zhwiki",
    }
)

SHORT_EXAMPLE_FLAGS = {
    "bwb": "BWB",
    "globalvoices": "GlobalVoices",
    "guofeng": "Guofeng",
    "leipzig": "Leipzig",
    "literary": "literary",
    "mac": "MAC",
    "mnbvc": "MNBVC",
    "multiun": "MultiUN",
    "news-commentary": "NewsComm",
    "news-commentary11": "NewsComm",
    "opensubtitles": "OpenSub",
    "opus": "OPUS",
    "ted2020": "TED2020",
    "unpc": "UNPC",
    "wmt": "WMT",
    "zhwiki": "zhwiki",
}


def anki_example_field_metadata(
    *,
    source: str,
    flag: str = "",
    generated: bool = False,
) -> tuple[str, str]:
    """Return Anki ExampleSource/ExampleFlag using studied-deck migration rules."""

    source = source.strip()
    flag = flag.strip()
    source_key = source.casefold()
    if generated or source_key in {LLM_GENERATED_EXAMPLE_SOURCE, EXAMPLE_SOURCE_LLM_GENERATED_LEGACY}:
        return LLM_GENERATED_EXAMPLE_SOURCE, LLM_GENERATED_EXAMPLE_FLAG
    if flag == LLM_GENERATED_EXAMPLE_FLAG:
        return LLM_GENERATED_EXAMPLE_SOURCE, LLM_GENERATED_EXAMPLE_FLAG
    if source_key == "tatoeba (unfiltered)":
        return EXAMPLE_SOURCE_TATOEBA, "unfiltered"
    if source_key == EXAMPLE_SOURCE_TATOEBA:
        return EXAMPLE_SOURCE_TATOEBA, short_example_flag(flag)
    if is_corpus_example_source(source):
        return EXAMPLE_SOURCE_CORPUS, short_example_flag(flag or source)
    return source, short_example_flag(flag)


def is_corpus_example_source(source: str) -> bool:
    """Return whether a source name should be stored as corpus evidence."""

    source_key = source.casefold().strip()
    if not source_key:
        return False
    first_token = source_key.split()[0]
    first_root = first_token.split(":", 1)[0]
    return (
        first_token in CORPUS_EXAMPLE_SOURCE_KEYS
        or first_root in CORPUS_EXAMPLE_SOURCE_KEYS
        or first_token.startswith("mnbvc_")
        or first_token.startswith("opus")
        or first_token.startswith("wmt_news_")
    )


def short_example_flag(value: str) -> str:
    """Return the short display flag used in ExampleFlag."""

    raw = value.strip()
    if not raw:
        return ""
    token = raw.split()[0].strip()
    if ":" in token:
        prefix, suffix = token.split(":", 1)
        if prefix.casefold() in {"opus", "wmt", "mnbvc"} and suffix.strip():
            token = suffix.strip()
    normalized = token.casefold()
    if normalized.startswith("mnbvc_"):
        return "MNBVC"
    if normalized.startswith("wmt_news_"):
        return "WMT"
    return SHORT_EXAMPLE_FLAGS.get(normalized, token)


__all__ = [
    "CORPUS_EXAMPLE_SOURCE_KEYS",
    "EXAMPLE_SOURCE_CORPUS",
    "EXAMPLE_SOURCE_LLM_GENERATED_LEGACY",
    "EXAMPLE_SOURCE_TATOEBA",
    "anki_example_field_metadata",
    "is_corpus_example_source",
    "short_example_flag",
]
