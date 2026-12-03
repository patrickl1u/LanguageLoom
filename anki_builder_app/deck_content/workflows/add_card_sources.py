"""Stable source labels shared by add-card workflows."""

from anki_builder_app.content.llm.sense_fallback.models import (
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
)

SOURCE_WIKTIONARY = "wiktionary"
SOURCE_TATOEBA = "tatoeba"
SOURCE_CEDICT = "cedict"
SOURCE_LLM = LLM_GENERATED_EXAMPLE_SOURCE
SOURCE_MISSING = "missing"
LLM_GENERATED_FLAG = LLM_GENERATED_EXAMPLE_FLAG
