"""Card template abstractions for Anki note shapes."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Mapping

from .bundles import render_definitions
from .candidate_helpers import ALT_FORMS_SEPARATOR
from .schema import (
    DEFAULT_REQUIRED_MODEL_FIELDS,
    NOTE_KEY_SEPARATOR,
    build_note_key as _build_chinese_note_key,
)

CHINESE_VOCAB_TEMPLATE_ID = "chinese-vocab-v1"
JAPANESE_VOCAB_TEMPLATE_ID = "japanese-vocab-v1"
EDIT_ACTION_REDO_WORD_AUDIO = "edit.redo_word_audio"
EDIT_ACTION_NEW_EXAMPLE = "edit.new_example"
EDIT_ACTION_EDIT_EXAMPLE = "edit.edit_example"
EDIT_ACTION_CUSTOM_EXAMPLE = "edit.custom_example"
EDIT_ACTION_CUSTOM_DEFINITION = "edit.custom_definition"
EDIT_ACTION_LOOKUP_DEFINITION = "edit.lookup_definition"
EDIT_ACTION_ADD_IMAGE = "edit.add_image"
EDIT_ACTION_REBUILD_CARD = "edit.rebuild_card"
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class EditStateFieldMap:
    """Template fields edit workflows use for labels and actions."""

    primary: str
    secondary: str | None = None
    part_of_speech: str | None = None
    pronunciation: str | None = None


@dataclass(frozen=True)
class CardTemplateFieldData:
    """Template-neutral field inputs for a generated card."""

    primary: str
    secondary: str
    part_of_speech_label: str
    part_of_speech_key: str
    pronunciation: str
    word_audio_field: str
    sentence_audio_field: str
    example_html: str
    example_translation: str
    example_source: str
    example_flag: str
    definitions: tuple[str, ...]
    definition_source: str
    definition_flag: str
    language_notes_html: str
    image_field: str
    image_front_field: str
    notes: str
    alt_forms: str
    source: str
    etymology_number: int = 0


@dataclass(frozen=True)
class TemplateEditAction:
    """Editable UI action supported by a card template."""

    action_id: str
    label: str
    field_names: tuple[str, ...] = ()

@dataclass(frozen=True)
class ParsedTemplateFields:
    """Template-derived values used by edit workflows for one existing note."""

    note_key: str
    primary: str
    secondary: str
    part_of_speech: str
    pronunciation: str
    display_label: str


@dataclass(frozen=True)
class CardTemplate:
    """Anki note shape used by profile-scoped workflows."""

    template_id: str
    required_fields: tuple[str, ...]
    note_key_field: str
    lookup_fields: tuple[str, ...]
    edit_state_fields: EditStateFieldMap
    multi_value_lookup_fields: tuple[str, ...] = ()
    multi_value_separator: str = ALT_FORMS_SEPARATOR
    definition_field: str | None = None
    definition_flag_field: str | None = None
    definition_source_field: str | None = None
    example_field: str | None = None
    example_translation_field: str | None = None
    example_flag_field: str | None = None
    example_source_field: str | None = None
    word_audio_field: str | None = None
    sentence_audio_field: str | None = None
    alt_forms_field: str | None = None
    image_fields: tuple[tuple[str, str], ...] = ()
    pronunciation_label: str = "Pronunciation"
    edit_actions: tuple[TemplateEditAction, ...] = ()
    rebuild_enabled: bool = False

    def edit_action_ids(self) -> tuple[str, ...]:
        """Return supported edit action ids in display order."""

        return tuple(action.action_id for action in self.edit_actions)

    def editable_field_names(self) -> tuple[str, ...]:
        """Return unique field names that template edit actions may update."""

        names: list[str] = []
        for action in self.edit_actions:
            for field_name in action.field_names:
                if field_name and field_name not in names:
                    names.append(field_name)
        return tuple(names)

    def supports_edit_action(self, action_id: str) -> bool:
        """Return whether this template supports a Discord edit action."""

        if action_id == EDIT_ACTION_REBUILD_CARD and not self.rebuild_enabled:
            return False
        return action_id in self.edit_action_ids()

    def field_value(self, fields: Mapping[str, str], field_name: str | None) -> str:
        """Return one rendered field value, or an empty string when absent."""

        if not field_name:
            return ""
        return fields.get(field_name, "")

    def require_field(self, field_name: str | None, purpose: str) -> str:
        """Return a configured field or reject an unsupported operation."""

        if field_name:
            return field_name
        raise ValueError(f"{purpose} requires a card template field")

    def render_candidate_fields(self, data: CardTemplateFieldData) -> dict[str, str]:
        """Return Anki field HTML for one generated note candidate."""

        raise NotImplementedError(f"{self.template_id} does not render generated notes")

    def candidate_note_key(self, fields: Mapping[str, str]) -> str:
        """Return the note key rendered by this template."""

        note_key = self.field_value(fields, self.note_key_field)
        if not note_key:
            raise ValueError(f"{self.template_id} did not render {self.note_key_field}")
        return note_key

    def parse_existing_fields(self, fields: Mapping[str, str]) -> ParsedTemplateFields:
        """Return template-specific values extracted from existing Anki fields."""

        state_fields = self.edit_state_fields
        return ParsedTemplateFields(
            note_key=self.field_value(fields, self.note_key_field),
            primary=self.display_field_value(fields, state_fields.primary),
            secondary=self.display_field_value(fields, state_fields.secondary),
            part_of_speech=self.display_field_value(fields, state_fields.part_of_speech),
            pronunciation=self.display_field_value(fields, state_fields.pronunciation),
            display_label=self.display_label(fields),
        )

    def display_label(self, fields: Mapping[str, str]) -> str:
        """Return the compact card label shown in Discord edit sessions."""

        primary = self.display_field_value(fields, self.edit_state_fields.primary)
        secondary = self.display_field_value(fields, self.edit_state_fields.secondary)
        if primary and secondary:
            return f"{primary} ({secondary})"
        return primary or secondary or "untitled card"

    def display_field_value(self, fields: Mapping[str, str], field_name: str | None) -> str:
        """Return one field value decoded for Discord-facing display."""

        return html.unescape(self.field_value(fields, field_name))

    def render_edit_card(self, fields: Mapping[str, str]) -> str:
        """Return Discord message text summarizing an editable card."""

        state_fields = self.edit_state_fields
        primary = self.display_field_value(fields, state_fields.primary)
        secondary = self.display_field_value(fields, state_fields.secondary)
        pos = self.display_field_value(fields, state_fields.part_of_speech)
        pronunciation = self.display_field_value(fields, state_fields.pronunciation)
        heading = f"**{primary or secondary or 'untitled card'}**"
        if primary and secondary:
            heading += f" ({secondary})"
        if pos:
            heading += f"  -  {pos}"

        lines = [heading]
        pronunciation_parts = []
        if state_fields.pronunciation:
            pronunciation_parts.append(f"{self.pronunciation_label}: `{pronunciation}`")
        if self.word_audio_field:
            pronunciation_parts.append(
                f"Word audio: {_field_status(fields, self.word_audio_field)}"
            )
        if self.sentence_audio_field:
            pronunciation_parts.append(
                f"Sentence audio: {_field_status(fields, self.sentence_audio_field)}"
            )
        if pronunciation_parts:
            lines.append("  |  ".join(pronunciation_parts))

        if self.image_fields:
            image_statuses = [
                f"{label} {_field_status(fields, field_name)}"
                for label, field_name in self.image_fields
            ]
            lines.append("Images: " + "  ".join(image_statuses))

        definition = _strip_html(self.field_value(fields, self.definition_field))[:150]
        example = _strip_html(self.field_value(fields, self.example_field))[:100]
        example_translation = _strip_html(
            self.field_value(fields, self.example_translation_field)
        )[:100]
        if definition:
            lines.append(f"Definition: {definition}")
        if example:
            lines.append(f"Example: {example}")
        if example_translation:
            lines.append(f"Translation: {example_translation}")
        return "\n".join(lines)


@dataclass(frozen=True)
class CardTemplateRegistry:
    """Lookup table for configured card templates."""

    templates: Mapping[str, CardTemplate]

    def get(self, template_id: str) -> CardTemplate:
        """Return a card template by id."""

        try:
            return self.templates[template_id]
        except KeyError as exc:
            raise ValueError(f"unknown card template: {template_id}") from exc


class ChineseVocabTemplate(CardTemplate):
    """Current Chinese vocabulary Anki note template."""

    def __init__(self) -> None:
        super().__init__(
            template_id=CHINESE_VOCAB_TEMPLATE_ID,
            required_fields=tuple(DEFAULT_REQUIRED_MODEL_FIELDS),
            note_key_field="NoteKey",
            lookup_fields=("Traditional", "Simplified", "AltForms"),
            edit_state_fields=EditStateFieldMap(
                primary="Traditional",
                secondary="Simplified",
                part_of_speech="POS",
                pronunciation="Pinyin",
            ),
            multi_value_lookup_fields=("AltForms",),
            definition_field="Definition",
            definition_flag_field="DefinitionFlag",
            definition_source_field="DefinitionSource",
            example_field="ExampleFrag",
            example_flag_field="ExampleFlag",
            example_source_field="ExampleSource",
            word_audio_field="Audio",
            sentence_audio_field="SentenceAudio",
            alt_forms_field="AltForms",
            image_fields=(("Back", "Image"), ("Front", "ImageFront")),
            pronunciation_label="Pinyin",
            edit_actions=_chinese_vocab_edit_actions(),
            rebuild_enabled=True,
        )

    def render_candidate_fields(self, data: CardTemplateFieldData) -> dict[str, str]:
        """Return Anki field HTML for one generated Chinese vocabulary note."""

        return {
            "NoteKey": _build_chinese_note_key(
                data.primary,
                data.secondary,
                data.part_of_speech_key,
                data.pronunciation,
                etymology_number=data.etymology_number,
            ),
            "Traditional": html.escape(data.primary),
            "Simplified": html.escape(data.secondary),
            "POS": html.escape(data.part_of_speech_label),
            "Pinyin": html.escape(data.pronunciation),
            "Audio": data.word_audio_field,
            "SentenceAudio": data.sentence_audio_field,
            "ExampleFrag": data.example_html,
            "ExampleFlag": html.escape(data.example_flag),
            "ExampleSource": html.escape(data.example_source),
            "Definition": render_definitions(list(data.definitions)),
            "DefinitionFlag": html.escape(data.definition_flag),
            "DefinitionSource": html.escape(data.definition_source),
            "CharBreakdown": data.language_notes_html,
            "Image": data.image_field,
            "ImageFront": data.image_front_field,
            "Notes": data.notes,
            "AltForms": html.escape(data.alt_forms),
            "Source": html.escape(data.source),
        }


class JapaneseVocabTemplate(CardTemplate):
    """Japanese vocabulary Anki note template."""

    def __init__(self) -> None:
        super().__init__(
            template_id=JAPANESE_VOCAB_TEMPLATE_ID,
            required_fields=(
                "NoteKey",
                "Expression",
                "Kana",
                "POS",
                "Audio",
                "ExampleFrag",
                "ExampleTranslation",
                "ExampleFlag",
                "ExampleSource",
                "Definition",
                "DefinitionFlag",
                "DefinitionSource",
                "CharacterBreakdown",
                "Image",
                "Source",
                "ImageFront",
                "Notes",
                "AltForms",
                "SentenceAudio",
            ),
            note_key_field="NoteKey",
            lookup_fields=("Expression", "Kana", "AltForms"),
            edit_state_fields=EditStateFieldMap(
                primary="Expression",
                secondary="Kana",
                part_of_speech="POS",
                pronunciation="Kana",
            ),
            multi_value_lookup_fields=("AltForms",),
            definition_field="Definition",
            definition_flag_field="DefinitionFlag",
            definition_source_field="DefinitionSource",
            example_field="ExampleFrag",
            example_translation_field="ExampleTranslation",
            example_flag_field="ExampleFlag",
            example_source_field="ExampleSource",
            word_audio_field="Audio",
            sentence_audio_field="SentenceAudio",
            alt_forms_field="AltForms",
            image_fields=(("Back", "Image"), ("Front", "ImageFront")),
            pronunciation_label="Kana",
            edit_actions=_japanese_vocab_edit_actions(),
            rebuild_enabled=True,
        )

    def render_candidate_fields(self, data: CardTemplateFieldData) -> dict[str, str]:
        """Return Anki field HTML for one generated Japanese vocabulary note."""

        return {
            "NoteKey": _build_japanese_note_key(
                data.primary,
                data.secondary,
                data.part_of_speech_key,
                data.pronunciation,
            ),
            "Expression": html.escape(data.primary),
            "Kana": html.escape(data.secondary or data.pronunciation),
            "POS": html.escape(data.part_of_speech_label),
            "Audio": data.word_audio_field,
            "SentenceAudio": data.sentence_audio_field,
            "ExampleFrag": data.example_html,
            "ExampleTranslation": html.escape(data.example_translation),
            "ExampleFlag": html.escape(data.example_flag),
            "ExampleSource": html.escape(data.example_source),
            "Definition": render_definitions(list(data.definitions)),
            "DefinitionFlag": html.escape(data.definition_flag),
            "DefinitionSource": html.escape(data.definition_source),
            "CharacterBreakdown": data.language_notes_html,
            "Image": data.image_field,
            "ImageFront": data.image_front_field,
            "Notes": data.notes,
            "AltForms": html.escape(data.alt_forms),
            "Source": html.escape(data.source),
        }


def _chinese_vocab_edit_actions() -> tuple[TemplateEditAction, ...]:
    return (
        TemplateEditAction(
            EDIT_ACTION_REDO_WORD_AUDIO,
            "Redo Word Audio",
            ("Audio", "Pinyin"),
        ),
        TemplateEditAction(
            EDIT_ACTION_NEW_EXAMPLE,
            "New Example",
            ("ExampleFrag", "ExampleSource", "ExampleFlag", "SentenceAudio"),
        ),
        TemplateEditAction(
            EDIT_ACTION_EDIT_EXAMPLE,
            "Edit Example",
            ("ExampleFrag", "ExampleSource", "ExampleFlag", "SentenceAudio"),
        ),
        TemplateEditAction(
            EDIT_ACTION_CUSTOM_EXAMPLE,
            "Custom Example",
            ("ExampleFrag", "ExampleSource", "ExampleFlag", "SentenceAudio"),
        ),
        TemplateEditAction(
            EDIT_ACTION_CUSTOM_DEFINITION,
            "Custom Definition",
            ("Definition", "DefinitionSource", "DefinitionFlag"),
        ),
        TemplateEditAction(
            EDIT_ACTION_LOOKUP_DEFINITION,
            "Lookup Definition",
            ("Definition", "DefinitionSource", "DefinitionFlag"),
        ),
        TemplateEditAction(
            EDIT_ACTION_ADD_IMAGE,
            "Add Image",
            ("Image", "ImageFront"),
        ),
        TemplateEditAction(
            EDIT_ACTION_REBUILD_CARD,
            "Rebuild Card",
            tuple(DEFAULT_REQUIRED_MODEL_FIELDS),
        ),
    )


def _japanese_vocab_edit_actions() -> tuple[TemplateEditAction, ...]:
    return (
        TemplateEditAction(
            EDIT_ACTION_REDO_WORD_AUDIO,
            "Redo Word Audio",
            ("Audio", "Kana"),
        ),
        TemplateEditAction(
            EDIT_ACTION_NEW_EXAMPLE,
            "New Example",
            (
                "ExampleFrag",
                "ExampleTranslation",
                "ExampleSource",
                "ExampleFlag",
                "SentenceAudio",
            ),
        ),
        TemplateEditAction(
            EDIT_ACTION_EDIT_EXAMPLE,
            "Edit Example",
            (
                "ExampleFrag",
                "ExampleTranslation",
                "ExampleSource",
                "ExampleFlag",
                "SentenceAudio",
            ),
        ),
        TemplateEditAction(
            EDIT_ACTION_CUSTOM_EXAMPLE,
            "Custom Example",
            (
                "ExampleFrag",
                "ExampleTranslation",
                "ExampleSource",
                "ExampleFlag",
                "SentenceAudio",
            ),
        ),
        TemplateEditAction(
            EDIT_ACTION_ADD_IMAGE,
            "Add Image",
            ("Image", "ImageFront"),
        ),
        TemplateEditAction(
            EDIT_ACTION_REBUILD_CARD,
            "Rebuild Card",
            (
                "NoteKey",
                "Expression",
                "Kana",
                "POS",
                "Audio",
                "ExampleFrag",
                "ExampleTranslation",
                "ExampleFlag",
                "ExampleSource",
                "Definition",
                "DefinitionFlag",
                "DefinitionSource",
                "CharacterBreakdown",
                "Image",
                "Source",
                "ImageFront",
                "Notes",
                "AltForms",
                "SentenceAudio",
            ),
        ),
    )


def _build_japanese_note_key(expression: str, kana: str, pos_key: str, reading: str) -> str:
    return NOTE_KEY_SEPARATOR.join(
        [expression.strip(), kana.strip(), pos_key.strip(), reading.strip()]
    )


def _field_status(fields: Mapping[str, str], field_name: str) -> str:
    return "present" if fields.get(field_name) else "missing"


def _strip_html(text: str) -> str:
    return _TAG_RE.sub("", html.unescape(text)).strip()
