"""Tests for sense-fallback prompt construction."""

from __future__ import annotations

import unittest

from anki_builder_app.content.llm.sense_fallback.models import (
    LlmDefinitionTask,
    LlmFallbackSense,
)
from anki_builder_app.content.llm.sense_fallback.prompts import (
    definition_user_prompt,
)


class SenseFallbackPromptConstructionTests(unittest.TestCase):
    def test_definition_prompt_contains_identity_and_sibling_constraints(
        self,
    ) -> None:
        prompt = definition_user_prompt(
            LlmDefinitionTask(
                term="water",
                primary="\u6c34",
                secondary="\u6c34",
                part_of_speech="Noun",
                sibling_senses=(
                    LlmFallbackSense(2, "a body of water"),
                ),
            )
        )

        self.assertIn('"term": "water"', prompt)
        self.assertIn('"part_of_speech": "Noun"', prompt)
        self.assertIn("a body of water", prompt)


if __name__ == "__main__":
    unittest.main()
