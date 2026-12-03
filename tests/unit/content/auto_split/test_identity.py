from __future__ import annotations

from dataclasses import replace
import unittest

from anki_builder_app.content.auto_split.identity import (
    is_sense_identity,
    json_string_payload_length,
    normalize_identity_text,
    policy_runtime_identity,
    sense_identity,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)


class AutoSplitIdentityTests(unittest.TestCase):
    def test_json_string_payload_length_counts_escaping(self) -> None:
        self.assertEqual(json_string_payload_length("plain"), 5)
        self.assertEqual(json_string_payload_length('"\\'), 4)

    def test_policy_runtime_identity_excludes_only_attestation_fields(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        identity = policy_runtime_identity(release)

        self.assertRegex(identity, r"^[0-9a-f]{64}$")
        self.assertEqual(
            identity,
            policy_runtime_identity(
                replace(release, attested=True, evidence_digests=("a" * 64,))
            ),
        )
        self.assertNotEqual(
            identity,
            policy_runtime_identity(replace(release, reviewer_b_seed=504)),
        )

    def test_identity_uses_normalized_versioned_canonical_json(self) -> None:
        composed = sense_identity(
            term="Ａ詞",
            part_of_speech=" Noun ",
            definition="one\u3000two",
            pronunciation="lu\u0308",
        )
        normalized = sense_identity(
            term="a詞",
            part_of_speech="noun",
            definition="one two",
            pronunciation="lü",
        )

        self.assertEqual(composed, normalized)
        self.assertTrue(is_sense_identity(composed))
        self.assertEqual(len(composed), len("sense-v1-") + 64)

    def test_each_field_and_delimiter_like_values_have_distinct_identities(self) -> None:
        base = dict(
            term="term",
            part_of_speech="noun",
            definition="a|b",
            pronunciation="p",
        )
        identities = {
            sense_identity(**base),
            sense_identity(**{**base, "term": "term|noun"}),
            sense_identity(**{**base, "part_of_speech": "noun|a"}),
            sense_identity(**{**base, "definition": "a", "pronunciation": "b|p"}),
            sense_identity(**{**base, "pronunciation": "other"}),
        }

        self.assertEqual(len(identities), 5)
        self.assertEqual(normalize_identity_text(" A\tB "), "a b")


if __name__ == "__main__":
    unittest.main()
