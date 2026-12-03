"""Propose or apply frequency-first ordering for new Anki cards.

The script is dry-run by default. It uses Anki's new-card ``due`` value as the
current position slot, then assigns those same slots to cards ordered by corpus
frequency descending.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, TypeVar

import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.configuration.runtime import load_bot_config
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.libs.anki_connect import (
    AnkiConnectClient,
    AnkiConnectError,
    AnkiConnectSettings,
    escape_anki_query_value,
)

DEFAULT_FREQ_DB = WORKSPACE_ROOT / "data" / "corpora" / "word_frequency.sqlite3"
DEFAULT_TERM_FIELDS = ("Simplified", "Traditional")
DEFAULT_FREQ_TABLE = "word_frequency"
DEFAULT_TERM_COLUMN = "term"
DEFAULT_COUNT_COLUMN = "count"
DEFAULT_APPLY_METHOD = "auto"
DEFAULT_APPLY_BATCH_SIZE = 50
DEFAULT_APPLY_REPORT_LIMIT = 50

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SPACE_RE = re.compile(r"\s+")

_T = TypeVar("_T")


@dataclass(frozen=True)
class NewCardSnapshot:
    """One unstudied new Anki card and the term candidates used for frequency."""

    card_id: int
    note_id: int
    deck_name: str
    current_due: int
    current_position: int
    display_term: str
    terms: tuple[str, ...]


@dataclass(frozen=True)
class CardOrderProposal:
    """One proposed position update for a new card."""

    card: NewCardSnapshot
    proposed_position: int
    proposed_due: int
    matched_term: str
    frequency: int


@dataclass(frozen=True)
class ApplySummary:
    """Summary of due-value updates sent to Anki."""

    updated_count: int
    skipped_count: int
    method: str


def main() -> int:
    """Run the frequency ordering report and optionally apply due updates."""
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    """Run the report with an explicitly owned HTTP transport."""

    args = _parse_args()
    _load_env(args.env_file)
    config = load_bot_config()

    deck_name = args.deck or config.resolved_anki_lookup_deck_name
    model_name = args.model or config.anki_model_name
    query = args.query or _default_query(deck_name, model_name, all_decks=args.all_decks)
    term_fields = tuple(args.term_field or DEFAULT_TERM_FIELDS)

    client = AnkiConnectClient(
        AnkiConnectSettings(
            args.anki_connect_url or config.anki_connect_url,
            config.anki_connect_timeout_seconds,
        ),
        http_client,
    )
    print(f"Query: {query}", file=sys.stderr)
    try:
        cards = load_new_cards(client, query=query, term_fields=term_fields)
    except AnkiConnectError as exc:
        print(f"AnkiConnect error: {exc}", file=sys.stderr)
        print(
            "If Anki is running on Windows, run this from PowerShell with "
            r".\.venv\Scripts\python.exe -m scripts.propose_new_card_frequency_order. "
            "WSL http://127.0.0.1:8765 points at WSL, not Windows.",
            file=sys.stderr,
        )
        return 2
    print(f"Unstudied new cards: {len(cards)}", file=sys.stderr)
    if not cards:
        return 0

    frequency_by_term = load_frequencies(
        args.frequency_db,
        {term for card in cards for term in card.terms},
        table=args.frequency_table,
        term_column=args.frequency_term_column,
        count_column=args.frequency_count_column,
    )
    proposals = build_proposals(cards, frequency_by_term)
    sorted_proposals = sort_proposals(proposals, args.sort)
    report_proposals = _limited_report_proposals(sorted_proposals, args)
    if report_proposals is not None:
        write_report(report_proposals, output=args.output)

    if args.apply:
        try:
            summary = apply_proposals(
                client,
                proposals,
                apply_method=args.apply_method,
                apply_top=args.apply_top,
                set_due_shift_rest=args.set_due_shift_rest,
                batch_size=max(1, args.apply_batch_size),
            )
        except AnkiConnectError as exc:
            print(f"AnkiConnect apply error: {exc}", file=sys.stderr)
            return 2
        print(
            f"Applied {summary.method} updates for {summary.updated_count} card(s); "
            f"left {summary.skipped_count} unchanged.",
            file=sys.stderr,
        )
    else:
        print("Dry run only. Re-run with --apply to update Anki new-card positions.", file=sys.stderr)
    return 0


def load_new_cards(
    client: AnkiConnectClient,
    *,
    query: str,
    term_fields: tuple[str, ...],
) -> list[NewCardSnapshot]:
    """Return unstudied new cards from AnkiConnect, ordered by current due slot."""

    raw_card_ids = client.invoke("findCards", {"query": query}) or []
    card_ids = [card_id for card_id in raw_card_ids if isinstance(card_id, int)]
    if not card_ids:
        return []

    card_rows = [
        row
        for row in (client.invoke("cardsInfo", {"cards": card_ids}) or [])
        if _is_unstudied_new_card(row)
    ]
    note_fields = _note_fields_for_rows(client, card_rows, term_fields)
    cards: list[NewCardSnapshot] = []
    for row in card_rows:
        card_id = _int_field(row, "cardId")
        if card_id <= 0:
            continue
        note_id = _note_id(row)
        fields = _fields_from_row(row) or note_fields.get(note_id, {})
        terms = term_candidates(fields, term_fields)
        cards.append(
            NewCardSnapshot(
                card_id=card_id,
                note_id=note_id,
                deck_name=str(row.get("deckName") or ""),
                current_due=_int_field(row, "due"),
                current_position=0,
                display_term=terms[0] if terms else "",
                terms=terms,
            )
        )

    ordered = sorted(cards, key=lambda card: (card.current_due, card.card_id))
    return [
        replace(card, current_position=index)
        for index, card in enumerate(ordered, start=1)
    ]


def load_frequencies(
    db_path: str | Path,
    terms: Iterable[str],
    *,
    table: str = DEFAULT_FREQ_TABLE,
    term_column: str = DEFAULT_TERM_COLUMN,
    count_column: str = DEFAULT_COUNT_COLUMN,
) -> dict[str, int]:
    """Return frequency counts for the supplied terms from the frequency DB."""

    unique_terms = sorted({term for term in terms if term})
    if not unique_terms:
        return {}

    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"frequency DB not found: {path}")

    table_sql = _quoted_identifier(table)
    term_sql = _quoted_identifier(term_column)
    count_sql = _quoted_identifier(count_column)
    frequency_by_term: dict[str, int] = {}
    connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    try:
        for chunk in _chunks(unique_terms, 500):
            placeholders = ", ".join("?" for _ in chunk)
            rows = connection.execute(
                f"SELECT {term_sql}, {count_sql} FROM {table_sql} WHERE {term_sql} IN ({placeholders})",
                chunk,
            )
            for term, count in rows:
                frequency_by_term[str(term)] = int(count)
    finally:
        connection.close()
    return frequency_by_term


def build_proposals(
    cards: Iterable[NewCardSnapshot],
    frequency_by_term: dict[str, int],
) -> list[CardOrderProposal]:
    """Return proposed frequency-first position assignments."""

    current_order = sorted(cards, key=lambda card: (card.current_position, card.current_due, card.card_id))
    due_slots = proposed_due_slots(current_order)
    scored = [
        (card, *_best_frequency(card.terms, frequency_by_term))
        for card in current_order
    ]
    proposed_order = sorted(
        scored,
        key=lambda item: (-item[2], item[0].current_position, item[0].card_id),
    )
    proposals_by_card: dict[int, CardOrderProposal] = {}
    for index, (card, matched_term, frequency) in enumerate(proposed_order, start=1):
        proposals_by_card[card.card_id] = CardOrderProposal(
            card=card,
            proposed_position=index,
            proposed_due=due_slots[index - 1],
            matched_term=matched_term,
            frequency=frequency,
        )
    return [proposals_by_card[card.card_id] for card in current_order]


def proposed_due_slots(cards: Iterable[NewCardSnapshot]) -> list[int]:
    """Return distinct Anki due values to assign to proposed positions."""

    card_list = list(cards)
    current_due_values = [card.current_due for card in card_list]
    if len(set(current_due_values)) == len(current_due_values):
        return current_due_values
    start = min(current_due_values, default=0)
    return list(range(start, start + len(card_list)))


def sort_proposals(proposals: Iterable[CardOrderProposal], mode: str) -> list[CardOrderProposal]:
    """Return proposals in the requested report order."""

    proposal_list = list(proposals)
    if mode == "current":
        return sorted(proposal_list, key=lambda item: item.card.current_position)
    if mode == "frequency":
        return sorted(
            proposal_list,
            key=lambda item: (-item.frequency, item.card.current_position, item.card.card_id),
        )
    return sorted(proposal_list, key=lambda item: item.proposed_position)


def write_report(proposals: Iterable[CardOrderProposal], *, output: str) -> None:
    """Write the proposed ordering report to stdout."""

    rows = [report_row(proposal) for proposal in proposals]
    if output == "json":
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if output in {"csv", "tsv"}:
        delimiter = "," if output == "csv" else "\t"
        writer = csv.DictWriter(sys.stdout, fieldnames=list(_REPORT_HEADERS), delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)
        return
    print(format_table(rows))


def report_row(proposal: CardOrderProposal) -> dict[str, object]:
    """Return one serializable report row."""

    card = proposal.card
    return {
        "current_position": card.current_position,
        "proposed_position": proposal.proposed_position,
        "current_due": card.current_due,
        "proposed_due": proposal.proposed_due,
        "frequency": proposal.frequency,
        "term": card.display_term,
        "matched_term": proposal.matched_term,
        "card_id": card.card_id,
        "note_id": card.note_id,
        "deck": card.deck_name,
    }


def format_table(rows: list[dict[str, object]]) -> str:
    """Return a simple fixed-width table."""

    if not rows:
        return "No unstudied new cards found."
    widths = {
        header: max(len(header), *(len(str(row[header])) for row in rows))
        for header in _REPORT_HEADERS
    }
    header_line = "  ".join(header.ljust(widths[header]) for header in _REPORT_HEADERS)
    divider = "  ".join("-" * widths[header] for header in _REPORT_HEADERS)
    body = [
        "  ".join(str(row[header]).ljust(widths[header]) for header in _REPORT_HEADERS)
        for row in rows
    ]
    return "\n".join([header_line, divider, *body])


def apply_proposals(
    client: AnkiConnectClient,
    proposals: Iterable[CardOrderProposal],
    *,
    apply_method: str = DEFAULT_APPLY_METHOD,
    apply_top: int | None = None,
    set_due_shift_rest: bool = False,
    batch_size: int = DEFAULT_APPLY_BATCH_SIZE,
) -> ApplySummary:
    """Apply proposed new-card ordering through AnkiConnect."""

    proposal_list = list(proposals)
    proposed_order = sort_proposals(proposal_list, "proposed")
    target_order = _apply_target_order(proposed_order, apply_top=apply_top)
    if apply_method == "auto":
        try:
            return _apply_reposition(client, proposal_list, target_order)
        except AnkiConnectError as exc:
            if not _unsupported_action_error(exc):
                raise
            if apply_top is not None and not set_due_shift_rest:
                raise AnkiConnectError(
                    action="repositionCards",
                    kind=ExternalCallFailureKind.REJECTED,
                    message=(
                        "repositionCards is unsupported by this AnkiConnect install. "
                        "Top-only apply cannot be guaranteed with setSpecificValueOfCard "
                        "unless the rest of the new-card queue is shifted too. "
                        "Re-run with --apply-method set-due --set-due-shift-rest to rewrite "
                        "the affected queue positions, or update AnkiConnect."
                    ),
                    retryable=False,
                ) from exc
            print(
                "repositionCards is unsupported; falling back to setSpecificValueOfCard.",
                file=sys.stderr,
                flush=True,
            )
            return _apply_set_due(
                client,
                proposal_list,
                target_order,
                apply_top=apply_top,
                set_due_shift_rest=set_due_shift_rest,
                batch_size=batch_size,
            )
    if apply_method == "reposition":
        return _apply_reposition(client, proposal_list, target_order)
    if apply_method == "set-due":
        return _apply_set_due(
            client,
            proposal_list,
            target_order,
            apply_top=apply_top,
            set_due_shift_rest=set_due_shift_rest,
            batch_size=batch_size,
        )
    raise ValueError(f"unsupported apply method: {apply_method!r}")


def _apply_reposition(
    client: AnkiConnectClient,
    proposals: list[CardOrderProposal],
    target_order: list[CardOrderProposal],
) -> ApplySummary:
    if not target_order:
        return ApplySummary(updated_count=0, skipped_count=len(proposals), method="repositionCards")
    starting_from = min((proposal.proposed_due for proposal in proposals), default=0)
    print(
        f"Repositioning {len(target_order)} of {len(proposals)} unstudied new card(s) "
        f"starting at due={starting_from}.",
        file=sys.stderr,
        flush=True,
    )
    client.invoke(
        "repositionCards",
        {
            "cards": [proposal.card.card_id for proposal in target_order],
            "startingFrom": starting_from,
            "step": 1,
            "randomize": False,
            "shift": True,
        },
    )
    return ApplySummary(
        updated_count=len(target_order),
        skipped_count=max(0, len(proposals) - len(target_order)),
        method="repositionCards",
    )


def _apply_set_due(
    client: AnkiConnectClient,
    proposals: list[CardOrderProposal],
    target_order: list[CardOrderProposal],
    *,
    apply_top: int | None,
    set_due_shift_rest: bool,
    batch_size: int,
) -> ApplySummary:
    if apply_top is not None and not set_due_shift_rest:
        raise AnkiConnectError(
            action="setSpecificValueOfCard",
            kind=ExternalCallFailureKind.REJECTED,
            message=(
                "--apply-top with --apply-method set-due cannot guarantee the requested "
                "front position without shifting the rest of the new-card queue. Add "
                "--set-due-shift-rest to allow that rewrite."
            ),
            retryable=False,
        )
    desired_order = _set_due_desired_order(proposals, target_order, shift_rest=set_due_shift_rest)
    desired_due = _set_due_desired_due_by_card(proposals, desired_order)
    updates = [
        (proposal, due)
        for proposal in desired_order
        for due in [desired_due.get(proposal.card.card_id)]
        if due is not None and proposal.card.current_due != due
    ]
    skipped = len(proposals) - len(updates)
    if not updates:
        return ApplySummary(updated_count=0, skipped_count=skipped, method="setSpecificValueOfCard")

    print(
        f"Applying due updates: {len(updates)} changed card(s), {skipped} already in place.",
        file=sys.stderr,
        flush=True,
    )
    applied = 0
    for batch in _chunks(updates, max(1, batch_size)):
        actions = [_set_due_action(proposal, due) for proposal, due in batch]
        result = client.invoke("multi", {"actions": actions})
        _raise_on_multi_errors(result)
        applied += len(batch)
        print(f"  applied {applied}/{len(updates)}", file=sys.stderr, flush=True)
    _verify_due_values(client, updates)
    return ApplySummary(updated_count=applied, skipped_count=skipped, method="setSpecificValueOfCard")


def _apply_target_order(
    proposed_order: list[CardOrderProposal],
    *,
    apply_top: int | None,
) -> list[CardOrderProposal]:
    if apply_top is None:
        return list(proposed_order)
    return proposed_order[: max(0, apply_top)]


def _set_due_desired_order(
    proposals: list[CardOrderProposal],
    target_order: list[CardOrderProposal],
    *,
    shift_rest: bool,
) -> list[CardOrderProposal]:
    if not shift_rest:
        return list(target_order)
    current_order = sorted(proposals, key=lambda proposal: proposal.card.current_position)
    target_ids = {proposal.card.card_id for proposal in target_order}
    return [
        *target_order,
        *(proposal for proposal in current_order if proposal.card.card_id not in target_ids),
    ]


def _set_due_desired_due_by_card(
    proposals: list[CardOrderProposal],
    desired_order: list[CardOrderProposal],
) -> dict[int, int]:
    current_order = sorted(proposals, key=lambda proposal: proposal.card.current_position)
    due_slots = proposed_due_slots(proposal.card for proposal in current_order)
    return {
        proposal.card.card_id: due_slots[index]
        for index, proposal in enumerate(desired_order)
    }


def _raise_on_multi_errors(result: object) -> None:
    if not isinstance(result, list):
        return
    errors: list[str] = []
    for item in result:
        if isinstance(item, dict) and item.get("error"):
            errors.append(str(item["error"]))
            continue
        action_result = item.get("result") if isinstance(item, dict) else item
        if action_result is False:
            errors.append("AnkiConnect returned false for a card update")
        elif isinstance(action_result, list) and action_result and action_result[0] is False:
            detail = f": {action_result[1]}" if len(action_result) > 1 else ""
            errors.append(f"AnkiConnect rejected a card update{detail}")
    if errors:
        raise AnkiConnectError(
            action="multi",
            kind=ExternalCallFailureKind.REJECTED,
            message="; ".join(errors),
            retryable=False,
        )


def _verify_due_values(
    client: AnkiConnectClient,
    updates: list[tuple[CardOrderProposal, int]],
) -> None:
    expected_by_card = {proposal.card.card_id: due for proposal, due in updates}
    rows = client.invoke("cardsInfo", {"cards": list(expected_by_card)}) or []
    mismatches: list[str] = []
    for row in rows:
        card_id = _int_field(row, "cardId")
        if card_id not in expected_by_card:
            continue
        actual_due = _int_field(row, "due")
        expected_due = expected_by_card[card_id]
        if actual_due != expected_due:
            mismatches.append(f"{card_id}: expected due={expected_due}, got due={actual_due}")
            if len(mismatches) >= 5:
                break
    if mismatches:
        raise AnkiConnectError(
            action="cardsInfo",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message="card due verification failed: " + "; ".join(mismatches),
            retryable=False,
        )


def _limited_report_proposals(
    sorted_proposals: list[CardOrderProposal],
    args: argparse.Namespace,
) -> list[CardOrderProposal] | None:
    if args.no_report:
        return None
    if args.limit is not None:
        return sorted_proposals[: max(0, args.limit)]
    if args.apply and not args.full_report and len(sorted_proposals) > DEFAULT_APPLY_REPORT_LIMIT:
        print(
            f"Showing first {DEFAULT_APPLY_REPORT_LIMIT} proposed rows before apply; "
            "use --full-report to print all rows or --no-report to skip this.",
            file=sys.stderr,
        )
        return sorted_proposals[:DEFAULT_APPLY_REPORT_LIMIT]
    return sorted_proposals


def _unsupported_action_error(exc: AnkiConnectError) -> bool:
    return "unsupported action" in str(exc).lower()


def _set_due_action(proposal: CardOrderProposal, due: int) -> dict[str, object]:
    return {
        "action": "setSpecificValueOfCard",
        "params": {
            "card": proposal.card.card_id,
            "keys": ["due"],
            "newValues": [due],
            "warning_check": True,
        },
    }


def term_candidates(fields: dict[str, str], term_fields: tuple[str, ...]) -> tuple[str, ...]:
    """Return cleaned term candidates from Anki fields in priority order."""

    terms: list[str] = []
    seen: set[str] = set()
    for field_name in term_fields:
        value = _clean_text(fields.get(field_name, ""))
        if not value or value in seen:
            continue
        seen.add(value)
        terms.append(value)
    return tuple(terms)


def _note_fields_for_rows(
    client: AnkiConnectClient,
    card_rows: list[dict],
    term_fields: tuple[str, ...],
) -> dict[int, dict[str, str]]:
    missing_note_ids = sorted({
        _note_id(row)
        for row in card_rows
        if _note_id(row) > 0 and not _has_any_term_field(row, term_fields)
    })
    if not missing_note_ids:
        return {}
    rows = client.invoke("notesInfo", {"notes": missing_note_ids}) or []
    fields_by_note: dict[int, dict[str, str]] = {}
    for row in rows:
        note_id = _int_field(row, "noteId")
        if note_id > 0:
            fields_by_note[note_id] = _fields_from_row(row)
    return fields_by_note


def _has_any_term_field(row: dict, term_fields: tuple[str, ...]) -> bool:
    fields = _fields_from_row(row)
    return any(fields.get(field_name, "").strip() for field_name in term_fields)


def _fields_from_row(row: dict) -> dict[str, str]:
    fields = row.get("fields") or {}
    if not isinstance(fields, dict):
        return {}
    values: dict[str, str] = {}
    for field_name, raw_value in fields.items():
        if isinstance(raw_value, dict):
            value = raw_value.get("value", "")
        else:
            value = raw_value
        values[str(field_name)] = str(value)
    return values


def _is_unstudied_new_card(row: dict) -> bool:
    return (
        _int_field(row, "queue") == 0
        and _int_field(row, "type") == 0
        and _int_field(row, "reps") == 0
    )


def _best_frequency(terms: tuple[str, ...], frequency_by_term: dict[str, int]) -> tuple[str, int]:
    best_term = ""
    best_count = 0
    for term in terms:
        count = frequency_by_term.get(term, 0)
        if count > best_count:
            best_term = term
            best_count = count
    return best_term, best_count


def _clean_text(value: str) -> str:
    text = html.unescape(str(value))
    text = _HTML_TAG_RE.sub("", text)
    return _SPACE_RE.sub(" ", text).strip()


def _note_id(row: dict) -> int:
    note_id = _int_field(row, "note")
    if note_id:
        return note_id
    return _int_field(row, "noteId")


def _int_field(row: dict, field_name: str) -> int:
    try:
        return int(row.get(field_name, 0) or 0)
    except (TypeError, ValueError):
        return 0


def _chunks(values: list[_T], size: int) -> Iterable[list[_T]]:
    for index in range(0, len(values), size):
        yield values[index:index + size]


def _quoted_identifier(value: str) -> str:
    if not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"unsafe SQLite identifier: {value!r}")
    return f'"{value}"'


def _default_query(deck_name: str, model_name: str, *, all_decks: bool = False) -> str:
    note_query = f'note:"{escape_anki_query_value(model_name)}" ' if model_name else ""
    if all_decks or not deck_name:
        return f"{note_query}is:new".strip()
    return f'deck:"{escape_anki_query_value(deck_name)}" {note_query}is:new'.strip()


def _load_env(env_file: str) -> None:
    _load_simple_env_file(Path(env_file), override=True)
    _load_simple_env_file(WORKSPACE_ROOT / ".env", override=False)


def _load_simple_env_file(path: Path, *, override: bool) -> None:
    """Load simple KEY=VALUE environment files without requiring python-dotenv."""

    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not _IDENTIFIER_RE.fullmatch(key):
            continue
        if not override and key in os.environ:
            continue
        os.environ[key] = _env_value(value)


def _env_value(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {"'", '"'}:
        return cleaned[1:-1]
    return cleaned


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="List frequency-first proposed positions for unstudied new cards.",
    )
    parser.add_argument(
        "--env-file",
        default=str(WORKSPACE_ROOT / ".env.prod"),
        help="Environment file to load. Defaults to .env.prod.",
    )
    parser.add_argument("--deck", help="Deck name. Defaults to ANKI_LOOKUP_DECK_NAME, then ANKI_DECK_NAME.")
    parser.add_argument("--model", help="Note type. Defaults to ANKI_MODEL_NAME from env.")
    parser.add_argument("--all-decks", action="store_true", help="Search the note type across all decks.")
    parser.add_argument("--anki-connect-url", help="AnkiConnect URL. Defaults to env config.")
    parser.add_argument("--query", help="Override the Anki browser query. Defaults to deck/model plus is:new.")
    parser.add_argument(
        "--frequency-db",
        type=Path,
        default=DEFAULT_FREQ_DB,
        help=f"Frequency SQLite DB. Defaults to {DEFAULT_FREQ_DB}.",
    )
    parser.add_argument("--frequency-table", default=DEFAULT_FREQ_TABLE)
    parser.add_argument("--frequency-term-column", default=DEFAULT_TERM_COLUMN)
    parser.add_argument("--frequency-count-column", default=DEFAULT_COUNT_COLUMN)
    parser.add_argument(
        "--term-field",
        action="append",
        default=[],
        help=(
            "Anki field to use for frequency lookup, in priority order. "
            "Repeatable. Defaults to Simplified then Traditional."
        ),
    )
    parser.add_argument(
        "--sort",
        choices=["proposed", "current", "frequency"],
        default="proposed",
        help="Report order. Defaults to proposed new study order.",
    )
    parser.add_argument(
        "--output",
        choices=["table", "csv", "tsv", "json"],
        default="table",
        help="Report output format. Defaults to table.",
    )
    parser.add_argument("--limit", type=int, help="Limit printed rows without limiting cards updated by --apply.")
    parser.add_argument(
        "--no-report",
        action="store_true",
        help="Skip printing the proposal rows. Useful with --apply on large decks.",
    )
    parser.add_argument(
        "--full-report",
        action="store_true",
        help=f"With --apply, print every row instead of the first {DEFAULT_APPLY_REPORT_LIMIT}.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Update each new card's due value in Anki. Omit for a dry-run report.",
    )
    parser.add_argument(
        "--apply-top",
        type=int,
        help=(
            "Only move the first N highest-frequency proposed cards to the front. "
            "Omit to reorder every unstudied new card."
        ),
    )
    parser.add_argument(
        "--apply-method",
        choices=["auto", "reposition", "set-due"],
        default=DEFAULT_APPLY_METHOD,
        help="AnkiConnect apply strategy. Defaults to auto.",
    )
    parser.add_argument(
        "--set-due-shift-rest",
        action="store_true",
        help=(
            "With --apply-method set-due and --apply-top, also rewrite the rest "
            "of the new-card queue so the selected top cards are actually first."
        ),
    )
    parser.add_argument(
        "--apply-batch-size",
        type=int,
        default=DEFAULT_APPLY_BATCH_SIZE,
        help=f"Number of card due updates per AnkiConnect multi request. Defaults to {DEFAULT_APPLY_BATCH_SIZE}.",
    )
    return parser.parse_args()


_REPORT_HEADERS = (
    "current_position",
    "proposed_position",
    "current_due",
    "proposed_due",
    "frequency",
    "term",
    "matched_term",
    "card_id",
    "note_id",
    "deck",
)


if __name__ == "__main__":
    raise SystemExit(main())
