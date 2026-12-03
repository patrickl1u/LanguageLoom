"""Select sense-split examples from contextual rating records.

This script is audit-only. It reads a sense-split preview JSON plus
``scripts/evaluation/rate_sense_split_examples.py`` output and writes selected examples.
It does not write to Anki.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


from scripts import WORKSPACE_ROOT


SCHEMA_VERSION = "v1-contextual-rating-selector"
DEFAULT_PREVIEW = WORKSPACE_ROOT / "runtime" / "sense_split_studied_candidates_v6_319_accounting_fixed.json"
DEFAULT_RATINGS = WORKSPACE_ROOT / "runtime" / "sense_split_contextual_ratings.json"
DEFAULT_OUTPUT_JSON = WORKSPACE_ROOT / "runtime" / "sense_split_contextual_selection.json"
DEFAULT_OUTPUT_TEXT = WORKSPACE_ROOT / "runtime" / "sense_split_contextual_selection.txt"


@dataclass(frozen=True)
class SelectionThresholds:
    min_confidence: float = 0.85
    min_sense_score: float = 0.85
    min_pos_score: float = 0.75
    min_usefulness_score: float = 0.65


def main() -> int:
    args = parse_args()
    preview = load_json(Path(args.preview))
    ratings = load_json(Path(args.ratings))
    thresholds = SelectionThresholds(
        min_confidence=args.min_confidence,
        min_sense_score=args.min_sense_score,
        min_pos_score=args.min_pos_score,
        min_usefulness_score=args.min_usefulness_score,
    )
    report = select_examples_from_ratings(
        preview,
        ratings,
        thresholds=thresholds,
        include_unrated=args.include_unrated,
    )
    report["inputs"] = {
        "preview": str(args.preview),
        "ratings": str(args.ratings),
    }
    write_json(Path(args.json), report)
    write_text(Path(args.text), format_text_report(report, sample_limit=args.sample_limit))
    print(f"wrote={args.json}")
    print(f"wrote={args.text}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", default=str(DEFAULT_PREVIEW), help="Sense-split preview JSON.")
    parser.add_argument("--ratings", default=str(DEFAULT_RATINGS), help="Contextual rating records JSON.")
    parser.add_argument("--json", default=str(DEFAULT_OUTPUT_JSON), help="Output JSON report path.")
    parser.add_argument("--text", default=str(DEFAULT_OUTPUT_TEXT), help="Output text report path.")
    parser.add_argument("--include-unrated", action="store_true", help="Include bundles with no rating records.")
    parser.add_argument("--sample-limit", type=int, default=80, help="Maximum detail rows in text output.")
    parser.add_argument("--min-confidence", type=float, default=0.85)
    parser.add_argument("--min-sense-score", type=float, default=0.85)
    parser.add_argument("--min-pos-score", type=float, default=0.75)
    parser.add_argument("--min-usefulness-score", type=float, default=0.65)
    return parser.parse_args()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def select_examples_from_ratings(
    preview_entries: list[dict[str, Any]],
    rating_records: list[dict[str, Any]],
    *,
    thresholds: SelectionThresholds | None = None,
    include_unrated: bool = False,
) -> dict[str, Any]:
    """Return an audit report selecting best rated candidates per sense."""

    thresholds = thresholds or SelectionThresholds()
    rating_index = build_rating_index(rating_records)
    summary = {
        "entries": 0,
        "bundles": 0,
        "senses": 0,
        "selected": 0,
        "no_accepted_candidate": 0,
        "unrated": 0,
        "dropped": 0,
        "disabled": 0,
        "original_selected": 0,
        "original_maps_elsewhere": 0,
        "original_rejected": 0,
        "original_unrated": 0,
    }
    output_entries: list[dict[str, Any]] = []

    for entry in preview_entries:
        output_bundles: list[dict[str, Any]] = []
        for bundle in entry.get("bundles") or []:
            note_key = str(bundle.get("current_note_key") or "")
            bundle_ratings = rating_index.get(note_key, [])
            if not bundle_ratings and not include_unrated:
                continue

            proposed_outputs = []
            for proposed in bundle.get("proposed") or []:
                selected = select_for_sense(bundle_ratings, int(proposed.get("sense_index") or 0), thresholds)
                original_status = classify_original(proposed, bundle_ratings)
                selected_payload = selection_payload(selected) if selected else None
                proposed_output = {
                    "sense_index": proposed.get("sense_index"),
                    "definition": proposed.get("definition", ""),
                    "original_decision": proposed.get("decision", ""),
                    "original_chosen_example": proposed.get("chosen_example"),
                    "original_rating_status": original_status,
                    "selected_example": selected_payload,
                    "status": sense_status(proposed, selected, bundle_ratings),
                }
                proposed_outputs.append(proposed_output)
                update_summary(summary, proposed_output, proposed)

            if proposed_outputs:
                output_bundles.append(
                    {
                        "current_note_key": note_key,
                        "pos": bundle.get("pos", ""),
                        "pinyin": bundle.get("pinyin", ""),
                        "rating_record_count": len(bundle_ratings),
                        "proposed": proposed_outputs,
                    }
                )

        if output_bundles:
            summary["entries"] += 1
            summary["bundles"] += len(output_bundles)
            output_entries.append(
                {
                    "term": entry.get("term", ""),
                    "traditional": entry.get("traditional", ""),
                    "simplified": entry.get("simplified", ""),
                    "bundles": output_bundles,
                }
            )

    return {
        "schema_version": SCHEMA_VERSION,
        "thresholds": asdict(thresholds),
        "summary": summary,
        "entries": output_entries,
    }


def build_rating_index(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Return rating records grouped by current note key."""

    index: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        task = record.get("task") or {}
        note_key = str(task.get("current_note_key") or "")
        if not note_key:
            continue
        index.setdefault(note_key, []).append(record)
    return index


def select_for_sense(
    records: list[dict[str, Any]],
    sense_index: int,
    thresholds: SelectionThresholds,
) -> dict[str, Any] | None:
    """Return the best accepted rating record for a specific sense."""

    accepted = [
        record
        for record in records
        if rating_matches_sense(record, sense_index, thresholds)
    ]
    if not accepted:
        return None
    return sorted(accepted, key=lambda record: rating_sort_key(record, sense_index), reverse=True)[0]


def rating_matches_sense(record: dict[str, Any], sense_index: int, thresholds: SelectionThresholds) -> bool:
    rating = record.get("rating") or {}
    if rating.get("decision") != "accept":
        return False
    if "label_error" in rating:
        return False
    if float(rating.get("confidence") or 0.0) < thresholds.min_confidence:
        return False
    if float(rating.get("sense_score") or 0.0) < thresholds.min_sense_score:
        return False
    if float(rating.get("pos_score") or 0.0) < thresholds.min_pos_score:
        return False
    if float(rating.get("usefulness_score") or 0.0) < thresholds.min_usefulness_score:
        return False
    matched = {int(value) for value in rating.get("matched_sense_indices") or [] if is_int_like(value)}
    best = int_or_none(rating.get("best_sense_index"))
    return best == sense_index or sense_index in matched


def rating_sort_key(record: dict[str, Any], sense_index: int) -> tuple[float, ...]:
    rating = record.get("rating") or {}
    candidate = ((record.get("task") or {}).get("candidate") or {})
    best_exact = 1.0 if int_or_none(rating.get("best_sense_index")) == sense_index else 0.0
    return (
        best_exact,
        float(rating.get("sense_score") or 0.0),
        float(rating.get("usefulness_score") or 0.0),
        float(rating.get("confidence") or 0.0),
        float(rating.get("pos_score") or 0.0),
        float(candidate.get("rank_score") or candidate.get("score") or 0.0),
    )


def classify_original(proposed: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    """Return how the original chosen example was rated, if available."""

    chosen = proposed.get("chosen_example") or {}
    zh = str(chosen.get("zh") or "").strip()
    sense_index = int(proposed.get("sense_index") or 0)
    if not zh:
        return {"status": "no_original_example"}
    matches = [
        record
        for record in records
        if str((((record.get("task") or {}).get("candidate") or {}).get("zh")) or "").strip() == zh
    ]
    if not matches:
        return {"status": "original_unrated"}
    best_record = sorted(matches, key=lambda record: rating_sort_key(record, sense_index), reverse=True)[0]
    rating = best_record.get("rating") or {}
    matched = {int(value) for value in rating.get("matched_sense_indices") or [] if is_int_like(value)}
    best = int_or_none(rating.get("best_sense_index"))
    if rating.get("decision") == "reject":
        status = "original_rejected"
    elif best == sense_index or sense_index in matched:
        status = "original_matches_sense"
    elif best is not None:
        status = "original_maps_elsewhere"
    else:
        status = "original_uncertain"
    return {
        "status": status,
        "decision": rating.get("decision", ""),
        "best_sense_index": best,
        "matched_sense_indices": sorted(matched),
        "confidence": rating.get("confidence", 0.0),
        "reason": rating.get("reason", ""),
    }


def sense_status(
    proposed: dict[str, Any],
    selected: dict[str, Any] | None,
    bundle_ratings: list[dict[str, Any]],
) -> str:
    decision = str(proposed.get("decision") or "")
    if decision == "drop":
        return "dropped"
    if decision == "disabled":
        return "disabled"
    if selected:
        return "selected"
    if not bundle_ratings:
        return "unrated"
    return "no_accepted_candidate"


def selection_payload(record: dict[str, Any]) -> dict[str, Any]:
    task = record.get("task") or {}
    candidate = task.get("candidate") or {}
    rating = record.get("rating") or {}
    return {
        "task_id": task.get("task_id", ""),
        "zh": candidate.get("zh", ""),
        "en": candidate.get("en", ""),
        "source": candidate.get("source", ""),
        "source_kinds": task.get("source_kinds", []),
        "source_sense_indices": task.get("source_sense_indices", []),
        "score": candidate.get("score", 0.0),
        "rank_score": candidate.get("rank_score", candidate.get("score", 0.0)),
        "decision": rating.get("decision", ""),
        "confidence": rating.get("confidence", 0.0),
        "sense_score": rating.get("sense_score", 0.0),
        "pos_score": rating.get("pos_score", 0.0),
        "usefulness_score": rating.get("usefulness_score", 0.0),
        "contextual_meaning_en": rating.get("contextual_meaning_en", ""),
        "matched_sense_indices": rating.get("matched_sense_indices", []),
        "best_sense_index": rating.get("best_sense_index"),
        "reason": rating.get("reason", ""),
    }


def update_summary(summary: dict[str, int], proposed_output: dict[str, Any], proposed: dict[str, Any]) -> None:
    summary["senses"] += 1
    status = proposed_output["status"]
    if status in summary:
        summary[status] += 1
    original_status = (proposed_output.get("original_rating_status") or {}).get("status")
    if original_status == "original_matches_sense" and proposed_output.get("selected_example"):
        selected_zh = proposed_output["selected_example"].get("zh", "")
        original_zh = ((proposed.get("chosen_example") or {}).get("zh") or "")
        if selected_zh == original_zh:
            summary["original_selected"] += 1
    elif original_status == "original_maps_elsewhere":
        summary["original_maps_elsewhere"] += 1
    elif original_status == "original_rejected":
        summary["original_rejected"] += 1
    elif original_status == "original_unrated":
        summary["original_unrated"] += 1


def is_int_like(value: object) -> bool:
    try:
        int(value)
    except (TypeError, ValueError):
        return False
    return True


def int_or_none(value: object) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def format_text_report(report: dict[str, Any], *, sample_limit: int) -> str:
    lines = ["Sense Split Contextual Selection"]
    inputs = report.get("inputs") or {}
    if inputs:
        lines.append(f"preview={inputs.get('preview', '')}")
        lines.append(f"ratings={inputs.get('ratings', '')}")
    summary = report.get("summary") or {}
    lines.append(
        "summary: "
        + " ".join(f"{key}={summary.get(key, 0)}" for key in sorted(summary))
    )
    lines.append("")

    rows_written = 0
    for entry in report.get("entries") or []:
        if rows_written >= sample_limit:
            break
        lines.append(f"=== {entry.get('term', '')} ===")
        for bundle in entry.get("bundles") or []:
            lines.append(
                f"current: {bundle.get('current_note_key', '')} "
                f"pos={bundle.get('pos', '')} pinyin={bundle.get('pinyin', '')} "
                f"ratings={bundle.get('rating_record_count', 0)}"
            )
            for proposed in bundle.get("proposed") or []:
                if rows_written >= sample_limit:
                    break
                rows_written += 1
                lines.extend(format_proposed_lines(proposed))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def format_proposed_lines(proposed: dict[str, Any]) -> list[str]:
    lines = [
        f"  sense {proposed.get('sense_index')} [{proposed.get('status')}]: "
        f"{proposed.get('definition', '')}"
    ]
    selected = proposed.get("selected_example")
    if selected:
        lines.append(
            f"    selected: [{selected.get('source', '')}] "
            f"best={selected.get('best_sense_index')} conf={selected.get('confidence')} "
            f"{selected.get('zh', '')}"
        )
        lines.append(f"    reason:   {selected.get('reason', '')}")
    else:
        lines.append("    selected: (none)")
    original_status = proposed.get("original_rating_status") or {}
    lines.append(
        "    original: "
        f"{original_status.get('status', '')} "
        f"best={original_status.get('best_sense_index', '')} "
        f"decision={original_status.get('decision', '')}"
    )
    if original_status.get("reason"):
        lines.append(f"    original reason: {original_status.get('reason', '')}")
    return lines


if __name__ == "__main__":
    raise SystemExit(main())
