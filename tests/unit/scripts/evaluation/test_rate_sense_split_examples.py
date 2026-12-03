"""Tests for audit-only contextual sense rating."""

from __future__ import annotations

import unittest

from anki_builder_app.content.examples.sense_matcher import (
    ContextualSense,
    ContextualSenseRaterSettings,
    OllamaContextualSenseRater,
    _parse_contextual_result,
)
from scripts.evaluation.rate_sense_split_examples import build_rating_tasks, cache_key


class ContextualSenseRaterTests(unittest.TestCase):
    def test_parse_contextual_result_normalizes_invalid_indices(self) -> None:
        senses = (
            ContextualSense(index=1, definition="first sense"),
            ContextualSense(index=2, definition="second sense"),
        )

        result = _parse_contextual_result(
            """
            {
              "decision": "accept",
              "confidence": 1.5,
              "sense_score": 0.9,
              "pos_score": 0.8,
              "usefulness_score": 0.7,
              "contextual_meaning_en": "second",
              "matched_sense_indices": [2, 99, "bad"],
              "best_sense_index": 1,
              "reason": "ok"
            }
            """,
            senses,
        )

        self.assertEqual(result.decision, "accept")
        self.assertEqual(result.confidence, 1.0)
        self.assertEqual(result.matched_sense_indices, (2, 1))
        self.assertEqual(result.best_sense_index, 1)

    def test_parse_contextual_result_downgrades_accept_without_match(self) -> None:
        result = _parse_contextual_result(
            """
            {
              "decision": "accept",
              "confidence": 0.9,
              "sense_score": 0.9,
              "pos_score": 0.9,
              "usefulness_score": 0.9,
              "contextual_meaning_en": "unclear",
              "matched_sense_indices": [],
              "best_sense_index": null,
              "reason": "no match"
            }
            """,
            (ContextualSense(index=1, definition="first sense"),),
        )

        self.assertEqual(result.decision, "maybe")
        self.assertFalse(result.accepted)

    def test_parse_contextual_result_ignores_think_block(self) -> None:
        result = _parse_contextual_result(
            """
            <think>{"not": "the answer"}</think>
            {
              "decision": "accept",
              "confidence": 0.9,
              "sense_score": 0.9,
              "pos_score": 0.9,
              "usefulness_score": 0.9,
              "contextual_meaning_en": "first",
              "matched_sense_indices": [1],
              "best_sense_index": 1,
              "reason": "ok"
            }
            """,
            (ContextualSense(index=1, definition="first sense"),),
        )

        self.assertEqual(result.decision, "accept")
        self.assertEqual(result.best_sense_index, 1)

    def test_contextual_rater_uses_deterministic_ollama_options(self) -> None:
        client = FakeChatClient(
            """
                    {
                      "decision": "accept",
                      "confidence": 0.9,
                      "sense_score": 0.9,
                      "pos_score": 0.9,
                      "usefulness_score": 0.9,
                      "contextual_meaning_en": "first",
                      "matched_sense_indices": [1],
                      "best_sense_index": 1,
                      "reason": "ok"
                    }
                    """
        )
        rater = OllamaContextualSenseRater(
            ContextualSenseRaterSettings(
                model="qwen3:14b",
                timeout_seconds=5,
                temperature=0.0,
                top_p=0.2,
                top_k=1,
                seed=7,
                num_predict=512,
                thinking=False,
            ),
            client,
        )

        rating = rater.rate(
            term="word",
            simplified="",
            pos="Noun",
            pinyin="word",
            sentence="word sentence",
            source="source",
            senses=(ContextualSense(index=1, definition="first sense"),),
        )

        payload = client.calls[0]
        self.assertEqual(payload["operation"], "contextual_sense_rating")
        self.assertEqual(
            payload["options"],
            {
                "temperature": 0.0,
                "top_p": 0.2,
                "top_k": 1,
                "seed": 7,
                "num_ctx": 8192,
                "num_predict": 512,
            },
        )
        self.assertTrue(payload["messages"][1]["content"].startswith("/no_think\n"))
        self.assertEqual(rating.decision, "accept")


class RatingTaskSelectionTests(unittest.TestCase):
    def test_build_rating_tasks_selects_and_dedupes_problem_candidates(self) -> None:
        entries = [
            {
                "term": "word",
                "traditional": "word",
                "simplified": "",
                "bundles": [
                    {
                        "current_note_key": "word-key",
                        "pos": "Noun",
                        "pinyin": "word",
                        "proposed": [
                            {
                                "sense_index": 1,
                                "definition": "first",
                                "decision": "review",
                                "chosen_example": {
                                    "zh": "same sentence",
                                    "en": "",
                                    "source": "zhwiki",
                                },
                                "candidate_examples": {
                                    "strict": [
                                        {
                                            "zh": "same sentence",
                                            "en": "",
                                            "source": "zhwiki",
                                            "rank_score": 10.0,
                                        }
                                    ]
                                },
                            },
                            {
                                "sense_index": 2,
                                "definition": "second",
                                "decision": "keep",
                                "chosen_example": {
                                    "zh": "same sentence",
                                    "en": "",
                                    "source": "zhwiki",
                                },
                                "candidate_examples": {},
                            },
                        ],
                    }
                ],
            }
        ]

        tasks = build_rating_tasks(
            entries,
            include_chosen=True,
            include_displayed_candidates=True,
            only_problematic=True,
            max_candidates_per_sense=3,
        )

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].source_sense_indices, (1, 2))
        self.assertEqual([sense.index for sense in tasks[0].senses], [1, 2])

    def test_cache_key_includes_senses(self) -> None:
        entries = [
            {
                "term": "word",
                "traditional": "word",
                "simplified": "",
                "bundles": [
                    {
                        "current_note_key": "word-key",
                        "pos": "Noun",
                        "pinyin": "word",
                        "proposed": [
                            {
                                "sense_index": 1,
                                "definition": "first",
                                "decision": "review",
                                "chosen_example": {"zh": "sentence", "source": "src"},
                                "candidate_examples": {},
                            }
                        ],
                    }
                ],
            }
        ]
        task = build_rating_tasks(
            entries,
            include_chosen=True,
            include_displayed_candidates=False,
            only_problematic=True,
            max_candidates_per_sense=0,
        )[0]

        self.assertEqual(cache_key("model-a", task), cache_key("model-a", task))
        self.assertNotEqual(cache_key("model-a", task), cache_key("model-b", task))
        self.assertNotEqual(
            cache_key("model-a", task, rater_options={"thinking": False}),
            cache_key("model-a", task, rater_options={"thinking": True}),
        )


class FakeChatClient:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[dict] = []

    def chat(
        self,
        *,
        operation: str,
        model: str,
        messages,
        options,
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str:
        self.calls.append(
            {
                "operation": operation,
                "model": model,
                "messages": list(messages),
                "options": dict(options),
                "timeout_seconds": timeout_seconds,
                "deadline_monotonic": deadline_monotonic,
            }
        )
        return self.content


if __name__ == "__main__":
    unittest.main()
