"""Definition override preparation shared by add and edit workflows."""

from __future__ import annotations

import html
import re

from anki_builder_app.content.definition_lookup import (
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.bundles import render_definitions
from anki_builder_app.deck_content.sense_split import split_definition_senses
from anki_builder_app.deck_content.templates import CardTemplate


_CUSTOM_SENSE_NUMBER_RE = re.compile(r"^\s*\d+[.)]\s*")


def authoritative_custom_definition_senses(
    override: DefinitionOverride,
) -> tuple[str, ...]:
    """Return the user's ordered lines as exact custom sense boundaries."""

    normalized = normalize_definition_override(override)
    if not normalized.has_definition:
        raise ValueError("custom definition cannot be empty")
    senses: list[str] = []
    seen: set[str] = set()
    for raw_line in normalized.definition.splitlines():
        definition = _CUSTOM_SENSE_NUMBER_RE.sub("", raw_line, count=1).strip()
        if not definition:
            raise ValueError("custom definition contains an empty sense")
        identity = definition.casefold()
        if identity in seen:
            raise ValueError("custom definition contains a duplicate sense")
        seen.add(identity)
        senses.append(definition)
    if not senses:
        raise ValueError("custom definition cannot be empty")
    return tuple(senses)


def definition_override_definitions(override: DefinitionOverride) -> list[str]:
    """Return normalized individual definitions from one reviewed override."""

    normalized = normalize_definition_override(override)
    if _looks_like_definition_list(normalized.definition):
        senses = split_definition_senses(normalized.definition)
        if senses:
            return [sense.definition for sense in senses]
    return [normalized.definition] if normalized.definition else []


def definition_update_fields(
    template: CardTemplate,
    override: DefinitionOverride,
) -> dict[str, str]:
    """Return complete Anki field updates for one reviewed definition."""

    normalized = normalize_definition_override(override)
    definition_field = template.require_field(
        template.definition_field,
        "updating definition",
    )
    source_field = template.require_field(
        template.definition_source_field,
        "updating definition source",
    )
    flag_field = template.require_field(
        template.definition_flag_field,
        "updating definition flag",
    )
    return {
        definition_field: render_definitions(
            definition_override_definitions(normalized)
        ),
        source_field: html.escape(normalized.source),
        flag_field: html.escape(normalized.definition_flag),
    }


def _looks_like_definition_list(value: str) -> bool:
    lines = [line for line in str(value or "").splitlines() if line.strip()]
    if len(lines) > 1:
        return True
    return (
        len(re.findall(r"(?:^|\n)\s*\d+[.)]\s+", str(value or ""))) > 1
        or "<br" in str(value).casefold()
    )
