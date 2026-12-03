"""Tests for strict sense-fallback response parsing."""

from __future__ import annotations

import unittest

from anki_builder_app.content.llm.sense_fallback.parsing import (
    clamp_float,
    extract_json_object,
    parse_generation_response,
)


class SenseFallbackParsingTests(unittest.TestCase):
    def test_extracts_json_and_normalizes_generated_candidates(self) -> None:
        response = (
            "<think>private reasoning</think>\n"
            '{"candidates":[{"zh":"\u4f8b\u53e5","register":"unknown"},'
            '{"zh":""}],"notes":"ok"}'
        )

        result = parse_generation_response(response)

        self.assertEqual(extract_json_object(response)[0], "{")
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].register, "modern")
        self.assertEqual(clamp_float("2.0"), 1.0)
        self.assertEqual(clamp_float("invalid"), 0.0)


if __name__ == "__main__":
    unittest.main()
