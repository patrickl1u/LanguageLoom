"""Read-only report of identical example choices for distinct dictionary senses.

This diagnostic consumes an existing frozen evaluation. It does not rerun or
modify the selector, its capture, policy, labels, or acceptance result.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from anki_builder_app.languages.chinese.script import to_simplified
from scripts.beginner_example_selector import digest


def diagnose(capture: dict, evaluation: dict) -> dict:
    if evaluation.get("capture_sha256") != digest(capture):
        raise ValueError("evaluation must bind the exact capture")
    cases = capture["cases"]
    selections = {item["id"]: item["selection"] for item in evaluation["cases"]}
    if set(selections) != {case["id"] for case in cases} or len(selections) != len(cases):
        raise ValueError("evaluation must cover every captured case exactly once")

    pairs = []
    for index, left in enumerate(cases):
        left_forms = tuple(sorted({to_simplified(x.strip()) for x in left["forms"]}))
        for right in cases[index + 1:]:
            right_forms = tuple(sorted({to_simplified(x.strip()) for x in right["forms"]}))
            if (
                left["split"] != right["split"]
                or left["pos"] != right["pos"]
                or left_forms != right_forms
                or left["sense"] == right["sense"]
            ):
                continue
            variants = {}
            for mode in ("old_beginner", "beginner"):
                first = selections[left["id"]][mode]["selected_ids"]
                second = selections[right["id"]][mode]["selected_ids"]
                variants[mode] = {
                    "shared_choices": len(set(first) & set(second)),
                    "left_choices": len(first),
                    "right_choices": len(second),
                    "identical_order": first == second,
                }
            pairs.append({
                "case_ids": [left["id"], right["id"]],
                "forms": list(left_forms),
                "pos": left["pos"],
                "senses": [left["sense"], right["sense"]],
                "variants": variants,
            })
    return {
        "schema": 1,
        "scope": "same forms and POS with different senses within one split",
        "capture_sha256": digest(capture),
        "evaluation_sha256": digest(evaluation),
        "quality_claim": "diagnostic only; overlap cannot establish sense correctness",
        "pairs": pairs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    capture = json.loads(args.capture.read_text())
    evaluation = json.loads(args.evaluation.read_text())
    args.output.write_text(
        json.dumps(diagnose(capture, evaluation), ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
