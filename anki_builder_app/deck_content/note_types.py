"""Canonical Anki note-type definitions used to provision empty user targets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from anki_builder_app.libs.anki_connect import AnkiClientProtocol, AnkiConnectError

from .templates import CHINESE_VOCAB_TEMPLATE_ID, JAPANESE_VOCAB_TEMPLATE_ID


MODEL_CREATE_MAX_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class AnkiCardLayout:
    """One card layout within an Anki note type."""

    name: str
    front: str
    back: str


@dataclass(frozen=True, slots=True)
class AnkiNoteTypeAdditiveMigration:
    """One field and back-template addition for an existing note type."""

    field_name: str
    field_index: int
    back_template_block: str


@dataclass(frozen=True, slots=True)
class AnkiNoteTypeDefinition:
    """Portable note-type structure with no notes or scheduling data."""

    template_id: str
    fields: tuple[str, ...]
    css: str
    card_layouts: tuple[AnkiCardLayout, ...]
    additive_migrations: tuple[AnkiNoteTypeAdditiveMigration, ...] = ()

    def create_model_params(self, model_name: str) -> dict[str, object]:
        return {
            "modelName": model_name,
            "inOrderFields": list(self.fields),
            "css": self.css,
            "cardTemplates": [
                {
                    "Name": layout.name,
                    "Front": layout.front,
                    "Back": layout.back,
                }
                for layout in self.card_layouts
            ],
        }

    def ensure_model(
        self,
        client: AnkiClientProtocol,
        *,
        model_name: str,
        required_fields: Sequence[str],
    ) -> bool:
        """Create a missing model or migrate and validate an existing model."""

        model_names = _string_tuple(client.invoke("modelNames"), "modelNames")
        created = model_name not in model_names
        if created:
            self._create_missing_model(client, model_name=model_name)
        else:
            self._migrate_existing_model(
                client,
                model_name=model_name,
                required_fields=required_fields,
            )
        actual_fields = _string_tuple(
            client.invoke("modelFieldNames", {"modelName": model_name}),
            "modelFieldNames",
        )
        missing = [field for field in required_fields if field not in actual_fields]
        if missing:
            raise LookupError(
                f"note type {model_name!r} is missing required fields: "
                + ", ".join(missing)
            )
        return created

    def _create_missing_model(
        self,
        client: AnkiClientProtocol,
        *,
        model_name: str,
    ) -> None:
        params = self.create_model_params(model_name)
        for attempt in range(1, MODEL_CREATE_MAX_ATTEMPTS + 1):
            try:
                client.invoke("createModel", params)
                return
            except AnkiConnectError as exc:
                if not exc.retryable:
                    raise
                model_names = _string_tuple(
                    client.invoke("modelNames"),
                    "modelNames",
                )
                if model_name in model_names:
                    return
                if attempt == MODEL_CREATE_MAX_ATTEMPTS:
                    raise

    def _migrate_existing_model(
        self,
        client: AnkiClientProtocol,
        *,
        model_name: str,
        required_fields: Sequence[str],
    ) -> None:
        actual_fields = _string_tuple(
            client.invoke("modelFieldNames", {"modelName": model_name}),
            "modelFieldNames",
        )
        migrations = {
            migration.field_name: migration for migration in self.additive_migrations
        }
        incompatible = [
            field
            for field in required_fields
            if field not in actual_fields and field not in migrations
        ]
        if incompatible:
            raise LookupError(
                f"note type {model_name!r} is missing required fields: "
                + ", ".join(incompatible)
            )
        applicable = tuple(
            migration
            for migration in self.additive_migrations
            if migration.field_name in required_fields
        )
        if not applicable:
            return

        templates = _model_templates(
            client.invoke("modelTemplates", {"modelName": model_name})
        )
        updated_templates = {
            card_name: dict(template) for card_name, template in templates.items()
        }
        templates_changed = False
        for migration in applicable:
            for template in updated_templates.values():
                back = template["Back"]
                field_marker = f"{{{{#{migration.field_name}}}}}"
                if field_marker not in back:
                    template["Back"] = f"{back}\n{migration.back_template_block}"
                    templates_changed = True

        for migration in applicable:
            if migration.field_name not in actual_fields:
                client.invoke(
                    "modelFieldAdd",
                    {
                        "modelName": model_name,
                        "fieldName": migration.field_name,
                        "index": migration.field_index,
                    },
                )
        if templates_changed:
            client.invoke(
                "updateModelTemplates",
                {
                    "model": {
                        "name": model_name,
                        "templates": updated_templates,
                    }
                },
            )


@dataclass(frozen=True, slots=True)
class AnkiNoteTypeRegistry:
    """Resolve canonical note-type definitions by card-template identity."""

    definitions: Mapping[str, AnkiNoteTypeDefinition]

    def contains(self, template_id: str) -> bool:
        """Return whether this registry owns a canonical note type."""

        return template_id in self.definitions

    def get(self, template_id: str) -> AnkiNoteTypeDefinition:
        try:
            return self.definitions[template_id]
        except KeyError as exc:
            raise ValueError(
                f"no Anki note-type definition for card template: {template_id}"
            ) from exc


def default_anki_note_type_registry() -> AnkiNoteTypeRegistry:
    """Return the canonical Chinese and Japanese vocabulary note types."""

    definitions = (
        _chinese_vocabulary_note_type(),
        _japanese_vocabulary_note_type(),
    )
    return AnkiNoteTypeRegistry(
        {definition.template_id: definition for definition in definitions}
    )


_COMMON_CSS = """
.card {
    font-size: 22px;
    text-align: center;
    padding: 18px;
}
.term  { font-size: 34px; font-weight: 700; margin-bottom: 8px; }
.pos   {
    display: inline-block; margin-top: 10px; padding: 4px 8px;
    text-transform: uppercase;
    font-size: 14px; border: 1px solid #888; border-radius: 6px;
}
.example { font-size: 24px; margin-top: 10px; }
.section { margin-top: 18px; text-align: left; }
.audio-row {
    display: flex;
    justify-content: center;
    align-items: center;
    gap: 32px;
    margin-top: 16px;
}
.audio-btn {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
}
.audio-label {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: #888;
}
.audio-word .replay-button svg { fill: #7aadff; }
.audio-sentence .replay-button svg { fill: #e8a0a0; }
.flag {
    display: inline-block; margin-top: 10px; padding: 4px 8px;
    font-size: 14px; border: 1px solid #888; border-radius: 6px;
}
img {
    max-width: 90%;
    max-height: 300px;
    display: block;
    margin: 12px auto 0 auto;
}
""".strip()


def _chinese_vocabulary_note_type() -> AnkiNoteTypeDefinition:
    css = (
        '.card {\n'
        '    font-family: "Noto Sans CJK SC", "PingFang SC", '
        '"Microsoft YaHei", sans-serif;\n'
        "}\n"
        ".simp { font-size: 34px; font-weight: 700; margin-bottom: 8px; }\n"
        ".pinyin { font-size: 22px; margin-top: 10px; }\n"
        + _COMMON_CSS
    )
    return AnkiNoteTypeDefinition(
        template_id=CHINESE_VOCAB_TEMPLATE_ID,
        fields=(
            "NoteKey",
            "Traditional",
            "Simplified",
            "POS",
            "Pinyin",
            "Audio",
            "ExampleFrag",
            "ExampleFlag",
            "ExampleSource",
            "Definition",
            "DefinitionFlag",
            "DefinitionSource",
            "CharBreakdown",
            "Image",
            "Source",
            "ImageFront",
            "Notes",
            "AltForms",
            "SentenceAudio",
        ),
        css=css,
        card_layouts=(
            AnkiCardLayout(
                name="Card 1",
                front=(
                    '<div class="term">{{Traditional}}</div>\n'
                    '{{#Simplified}}<div class="simp">{{Simplified}}</div>'
                    "{{/Simplified}}\n"
                    '{{#POS}}<div class="pos">{{POS}}</div>{{/POS}}\n'
                    '{{#ExampleFlag}}<div class="flag">{{ExampleFlag}}</div>'
                    "{{/ExampleFlag}}\n"
                    '{{#ExampleFrag}}<div class="example">{{ExampleFrag}}</div>'
                    "{{/ExampleFrag}}\n"
                    '{{#ImageFront}}<div class="img">{{ImageFront}}</div>'
                    "{{/ImageFront}}"
                ),
                back=_back_template(
                    pronunciation_field="Pinyin",
                    pronunciation_class="pinyin",
                    breakdown_field="CharBreakdown",
                ),
            ),
        ),
    )


def _japanese_vocabulary_note_type() -> AnkiNoteTypeDefinition:
    css = (
        '.card {\n'
        '    font-family: "Noto Sans JP", "Noto Sans CJK JP", '
        '"Hiragino Sans", "Yu Gothic", sans-serif;\n'
        "}\n"
        ".kana { font-size: 24px; margin-top: 10px; }\n"
        + _COMMON_CSS
    )
    return AnkiNoteTypeDefinition(
        template_id=JAPANESE_VOCAB_TEMPLATE_ID,
        fields=(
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
        css=css,
        card_layouts=(
            AnkiCardLayout(
                name="Card 1",
                front=(
                    '<div class="term">{{Expression}}</div>\n'
                    '{{#POS}}<div class="pos">{{POS}}</div>{{/POS}}\n'
                    '{{#ExampleFlag}}<div class="flag">{{ExampleFlag}}</div>'
                    "{{/ExampleFlag}}\n"
                    '{{#ExampleFrag}}<div class="example">{{ExampleFrag}}</div>'
                    "{{/ExampleFrag}}\n"
                    '{{#ImageFront}}<div class="img">{{ImageFront}}</div>'
                    "{{/ImageFront}}"
                ),
                back=_back_template(
                    pronunciation_field="Kana",
                    pronunciation_class="kana",
                    breakdown_field="CharacterBreakdown",
                    example_translation_field="ExampleTranslation",
                ),
            ),
        ),
        additive_migrations=(
            AnkiNoteTypeAdditiveMigration(
                field_name="ExampleTranslation",
                field_index=6,
                back_template_block=_example_translation_block("ExampleTranslation"),
            ),
        ),
    )


def _back_template(
    *,
    pronunciation_field: str,
    pronunciation_class: str,
    breakdown_field: str,
    example_translation_field: str | None = None,
) -> str:
    example_translation = (
        f"{_example_translation_block(example_translation_field)}\n"
        if example_translation_field
        else ""
    )
    return (
        "{{FrontSide}}\n"
        '<hr id="answer">\n'
        f'{{{{#{pronunciation_field}}}}}<div class="{pronunciation_class}">'
        f"{{{{{pronunciation_field}}}}}</div>{{{{/{pronunciation_field}}}}}\n"
        '<div class="audio-row">\n'
        '  {{#Audio}}<div class="audio-btn audio-word">'
        '<span class="audio-label">Word</span>{{Audio}}</div>{{/Audio}}\n'
        '  {{#SentenceAudio}}<div class="audio-btn audio-sentence">'
        '<span class="audio-label">Sentence</span>{{SentenceAudio}}</div>'
        "{{/SentenceAudio}}\n"
        "</div>\n"
        '{{#DefinitionFlag}}<div class="flag">{{DefinitionFlag}}</div>'
        "{{/DefinitionFlag}}\n"
        '{{#Definition}}<div class="section"><b>Definition</b><br>'
        "{{Definition}}</div>{{/Definition}}\n"
        f"{example_translation}"
        f'{{{{#{breakdown_field}}}}}<div class="section">'
        f"<b>Character breakdown</b><br>{{{{{breakdown_field}}}}}</div>"
        f"{{{{/{breakdown_field}}}}}\n"
        '{{#Notes}}<div class="section"><b>Usage notes</b><br>'
        "{{Notes}}</div>{{/Notes}}\n"
        '{{#AltForms}}<div class="section"><b>Also written</b><br>'
        "{{AltForms}}</div>{{/AltForms}}\n"
        '{{#Image}}<div class="section">{{Image}}</div>{{/Image}}\n'
        '{{#Source}}<div class="section"><a href="{{Source}}">Source</a>'
        "</div>{{/Source}}"
    )


def _example_translation_block(field_name: str) -> str:
    return (
        f'{{{{#{field_name}}}}}<div class="section example-translation">'
        f"<b>Example translation</b><br>{{{{{field_name}}}}}</div>"
        f"{{{{/{field_name}}}}}"
    )


def _model_templates(value: object) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict) or not value:
        raise ValueError("modelTemplates returned an invalid template mapping")
    result: dict[str, dict[str, str]] = {}
    for card_name, template in value.items():
        if (
            not isinstance(card_name, str)
            or not card_name
            or not isinstance(template, dict)
            or not isinstance(template.get("Front"), str)
            or not isinstance(template.get("Back"), str)
        ):
            raise ValueError("modelTemplates returned an invalid template mapping")
        result[card_name] = {
            "Front": template["Front"],
            "Back": template["Back"],
        }
    return result


def _string_tuple(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item for item in value
    ):
        raise ValueError(f"{label} returned an invalid string list")
    return tuple(value)
