from __future__ import annotations

import unittest
from dataclasses import replace

from anki_builder_app.content.auto_split.eligibility import request_eligibility_reason
from anki_builder_app.content.auto_split.identity import sense_identity
from anki_builder_app.content.auto_split.models import (
    AutoSplitReasonCode,
    AutoSplitRequest,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)


def _sense(definition: str, order: int) -> AutoSplitSenseInput:
    return AutoSplitSenseInput(
        sense_id=sense_identity(
            term="詞",
            part_of_speech="noun",
            definition=definition,
            pronunciation="cí",
        ),
        part_of_speech="noun",
        definition=definition,
        pronunciation="cí",
        preview_order=order,
    )


def _request() -> AutoSplitRequest:
    return AutoSplitRequest(
        term="詞",
        language_pack_id="chinese",
        card_template_id="template",
        senses=(_sense("first", 0), _sense("second", 1)),
    )


class AutoSplitEligibilityTests(unittest.TestCase):
    def test_valid_request_is_eligible(self) -> None:
        self.assertIsNone(
            request_eligibility_reason(
                _request(), INITIAL_AUTO_SPLIT_POLICY_RELEASE
            )
        )

    def test_local_gates_return_closed_reasons_without_external_work(self) -> None:
        request = _request()
        cases = (
            (replace(request, language_pack_id="japanese"), AutoSplitReasonCode.NOT_CHINESE),
            (replace(request, alternate_form_patch=True), AutoSplitReasonCode.ALTERNATE_FORM_PATCH),
            (replace(request, senses=request.senses[:1]), AutoSplitReasonCode.NOT_MULTI_SENSE),
            (
                replace(
                    request,
                    senses=(*request.senses, _sense("third", 2), _sense("fourth", 3)),
                ),
                AutoSplitReasonCode.NOT_MULTI_SENSE,
            ),
            (
                replace(
                    request,
                    senses=(
                        _sense(
                            "x"
                            * (
                                INITIAL_AUTO_SPLIT_POLICY_RELEASE.maximum_definition_characters
                                + 1
                            ),
                            0,
                        ),
                        request.senses[1],
                    ),
                ),
                AutoSplitReasonCode.INVALID_REQUEST,
            ),
            (
                replace(request, senses=(replace(request.senses[0], part_of_speech="Character"), request.senses[1])),
                AutoSplitReasonCode.CHARACTER_POS_DISABLED,
            ),
            (replace(request, term="bad\x00term"), AutoSplitReasonCode.INVALID_REQUEST),
            (replace(request, primary="x" * 129), AutoSplitReasonCode.INVALID_REQUEST),
            (replace(request, secondary="x" * 129), AutoSplitReasonCode.INVALID_REQUEST),
            (
                replace(request, senses=(request.senses[0], request.senses[0])),
                AutoSplitReasonCode.DUPLICATE_SENSE_IDENTITY,
            ),
        )
        for value, expected in cases:
            with self.subTest(expected=expected):
                self.assertIs(
                    request_eligibility_reason(
                        value, INITIAL_AUTO_SPLIT_POLICY_RELEASE
                    ),
                    expected,
                )

    def test_identity_must_match_current_content(self) -> None:
        request = _request()
        changed = replace(request.senses[0], definition="changed")

        self.assertIs(
            request_eligibility_reason(
                replace(request, senses=(changed, request.senses[1])),
                INITIAL_AUTO_SPLIT_POLICY_RELEASE,
            ),
            AutoSplitReasonCode.INVALID_REQUEST,
        )

    def test_bounds_count_compact_json_escaping(self) -> None:
        request = _request()
        accepted_definition = '"' * 80
        rejected_definition = '"' * 81

        accepted = replace(
            request,
            senses=(_sense(accepted_definition, 0), request.senses[1]),
        )
        rejected = replace(
            request,
            senses=(_sense(rejected_definition, 0), request.senses[1]),
        )
        whitespace_oversized = replace(
            request,
            senses=(_sense(" " * 161 + "x", 0), request.senses[1]),
        )

        self.assertIsNone(
            request_eligibility_reason(
                accepted, INITIAL_AUTO_SPLIT_POLICY_RELEASE
            )
        )
        self.assertIs(
            request_eligibility_reason(
                rejected, INITIAL_AUTO_SPLIT_POLICY_RELEASE
            ),
            AutoSplitReasonCode.INVALID_REQUEST,
        )
        self.assertIs(
            request_eligibility_reason(
                whitespace_oversized, INITIAL_AUTO_SPLIT_POLICY_RELEASE
            ),
            AutoSplitReasonCode.INVALID_REQUEST,
        )


if __name__ == "__main__":
    unittest.main()
