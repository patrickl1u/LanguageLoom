"""Configured language defaults for study-target workflows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from anki_builder_app.deck_content.templates import (
    CHINESE_VOCAB_TEMPLATE_ID,
    JAPANESE_VOCAB_TEMPLATE_ID,
)


@dataclass(frozen=True)
class LanguageProfileDefaults:
    """Default deck/profile values for one supported language."""

    language_pack_id: str
    card_template_id: str
    source_language: str
    target_language: str
    deck_name: str
    model_name: str
    display_name: str


@dataclass(frozen=True, slots=True)
class StudyTargetDefaults:
    """Language-profile defaults available to study-target workflows."""

    by_language_pack_id: Mapping[str, LanguageProfileDefaults]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "by_language_pack_id",
            MappingProxyType(dict(self.by_language_pack_id)),
        )

    def for_language(self, language_pack_id: str) -> LanguageProfileDefaults:
        """Return defaults for one normalized language-pack identifier."""

        normalized_id = language_pack_id.strip().casefold()
        try:
            return self.by_language_pack_id[normalized_id]
        except KeyError as exc:
            known = ", ".join(sorted(self.by_language_pack_id))
            raise ValueError(
                f"unknown language pack {normalized_id!r}; "
                f"expected one of: {known}"
            ) from exc


def default_study_target_defaults() -> StudyTargetDefaults:
    """Return the immutable default catalog of supported study targets."""

    return StudyTargetDefaults(
        {
            "chinese": LanguageProfileDefaults(
                language_pack_id="chinese",
                card_template_id=CHINESE_VOCAB_TEMPLATE_ID,
                source_language="en",
                target_language="zh",
                deck_name="Chinese",
                model_name="Chinese JSON Vocab+++",
                display_name="Chinese",
            ),
            "japanese": LanguageProfileDefaults(
                language_pack_id="japanese",
                card_template_id=JAPANESE_VOCAB_TEMPLATE_ID,
                source_language="en",
                target_language="ja",
                deck_name="Japanese",
                model_name="Japanese JSON Vocab",
                display_name="Japanese",
            ),
        }
    )
