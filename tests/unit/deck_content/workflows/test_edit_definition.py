"""Tests for neutral definition override preparation."""

from __future__ import annotations

import unittest

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.templates import (
    CardTemplate,
    ChineseVocabTemplate,
    EditStateFieldMap,
)
from anki_builder_app.deck_content.workflows.edit_definition import (
    authoritative_custom_definition_senses,
    definition_override_definitions,
    definition_update_fields,
)


class EditDefinitionTests(unittest.TestCase):
    def test_authoritative_custom_senses_preserve_lines_semicolons_and_order(
        self,
    ) -> None:
        self.assertEqual(
            authoritative_custom_definition_senses(
                DefinitionOverride(
                    "1. portrayal; portraiture\n\n2) realistic representation"
                )
            ),
            ("portrayal; portraiture", "realistic representation"),
        )

    def test_authoritative_custom_senses_reject_empty_and_duplicates(self) -> None:
        for definition, message in (
            ("  ", "cannot be empty"),
            ("1.\n2. usable", "empty sense"),
            ("First sense\nfirst sense", "duplicate sense"),
        ):
            with self.subTest(definition=definition):
                with self.assertRaisesRegex(ValueError, message):
                    authoritative_custom_definition_senses(
                        DefinitionOverride(definition)
                    )

    def test_numbered_override_produces_escaped_complete_field_updates(self) -> None:
        override = DefinitionOverride(
            "1. first & sense\n2) second sense",
            source="manual & reviewed",
            definition_flag="<reviewed>",
        )

        self.assertEqual(
            definition_override_definitions(override),
            ["first & sense", "second sense"],
        )
        self.assertEqual(
            definition_update_fields(ChineseVocabTemplate(), override),
            {
                "Definition": "1. first &amp; sense<br>2. second sense",
                "DefinitionSource": "manual &amp; reviewed",
                "DefinitionFlag": "&lt;reviewed&gt;",
            },
        )

    def test_single_override_is_normalized_and_numbered(self) -> None:
        override = DefinitionOverride("  one   <definition>  ", source="")

        self.assertEqual(
            definition_override_definitions(override),
            ["one <definition>"],
        )
        self.assertEqual(
            definition_update_fields(ChineseVocabTemplate(), override),
            {
                "Definition": "1. one &lt;definition&gt;",
                "DefinitionSource": "custom",
                "DefinitionFlag": "",
            },
        )

    def test_malformed_list_markup_falls_back_to_the_normalized_definition(self) -> None:
        override = DefinitionOverride("<br>")

        self.assertEqual(definition_override_definitions(override), ["<br>"])

    def test_template_must_expose_all_definition_fields(self) -> None:
        template = CardTemplate(
            template_id="no-definition",
            required_fields=("Expression",),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
        )

        with self.assertRaisesRegex(ValueError, "updating definition requires"):
            definition_update_fields(
                template,
                DefinitionOverride("definition"),
            )


if __name__ == "__main__":
    unittest.main()
