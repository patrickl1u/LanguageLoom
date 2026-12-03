"""Check notes missing word audio or sentence audio without modifying Anki."""

from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import load_dotenv
import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.libs.anki_connect import (
    AnkiConnectClient,
    AnkiConnectSettings,
    escape_anki_query_value,
)
from anki_builder_app.deck_content.candidate_helpers import split_alt_forms
from anki_builder_app.configuration.runtime import load_bot_config
from anki_builder_app.languages.chinese.script import lookup_variants
from anki_builder_app.tools.missing_media_notes import (
    active_notes,
    find_missing_media_notes,
    format_missing_media_report,
    media_notes_from_anki_info,
    progress_from_cards_info,
)


def main() -> int:
    """Run the missing-media checker and print a read-only report."""
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    """Run the checker with an explicitly owned HTTP transport."""
    args = _parse_args()
    _load_env(args.env_file)
    config = load_bot_config()
    deck_name = args.deck or config.resolved_anki_lookup_deck_name
    model_name = args.model or config.anki_model_name
    query = args.query or _default_query(deck_name, model_name, all_decks=args.all_decks)

    client = AnkiConnectClient(
        AnkiConnectSettings(
            args.anki_connect_url or config.anki_connect_url,
            config.anki_connect_timeout_seconds,
        ),
        http_client,
    )
    print(f"Query: {query}")
    note_ids = client.invoke("findNotes", {"query": query}) or []
    if args.word:
        note_ids = _filter_note_ids_for_words(client, note_ids, args.word)
    print(f"Notes scanned: {len(note_ids)}")
    if not note_ids:
        return 0

    rows = client.invoke("notesInfo", {"notes": note_ids}) or []
    notes = media_notes_from_anki_info(rows)
    progress_by_card = _card_progress_for_notes(client, notes)
    if not args.include_suspended:
        notes = active_notes(notes, progress_by_card)
    if args.reviewed_only:
        notes = _reviewed_notes(notes, progress_by_card)

    missing_notes = find_missing_media_notes(notes, mode=args.missing)
    if args.limit is not None:
        print(f"Total matching missing-media notes: {len(missing_notes)}")
    print(format_missing_media_report(_limited_notes(missing_notes, args.limit), progress_by_card))
    if args.limit is not None and len(missing_notes) > args.limit:
        print(f"... truncated {len(missing_notes) - args.limit} more missing-media notes")
    return 1 if missing_notes and args.fail_on_missing else 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only checker for Anki notes missing Audio or SentenceAudio.",
    )
    parser.add_argument(
        "--env-file",
        default=str(WORKSPACE_ROOT / ".env.prod"),
        help="Environment file to load. Defaults to .env.prod.",
    )
    parser.add_argument("--deck", help="Deck name. Defaults to ANKI_LOOKUP_DECK_NAME, then ANKI_DECK_NAME.")
    parser.add_argument("--model", help="Note type. Defaults to ANKI_MODEL_NAME from env.")
    parser.add_argument("--all-decks", action="store_true", help="Scan the note type across all decks.")
    parser.add_argument("--anki-connect-url", help="AnkiConnect URL. Defaults to env config.")
    parser.add_argument("--query", help="Override Anki browser query for custom scopes.")
    parser.add_argument(
        "--word",
        action="append",
        default=[],
        help="Restrict the report to notes matching a word, its simplified form, or AltForms. Repeatable.",
    )
    parser.add_argument(
        "--missing",
        choices=["any", "both", "audio", "sentence-audio"],
        default="any",
        help="Which missing media condition to report. Defaults to any.",
    )
    parser.add_argument(
        "--include-suspended",
        action="store_true",
        help="Include suspended cards. Defaults to active cards only.",
    )
    parser.add_argument(
        "--reviewed-only",
        action="store_true",
        help="Only report notes whose cards have at least one review.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit printed note rows while preserving the full exit-code check.",
    )
    parser.add_argument(
        "--fail-on-missing",
        action="store_true",
        help="Exit 1 when missing-media notes are found.",
    )
    return parser.parse_args()


def _load_env(env_file: str) -> None:
    path = Path(env_file)
    if path.exists():
        load_dotenv(path, override=True)
    load_dotenv(WORKSPACE_ROOT / ".env", override=False)


def _default_query(deck_name: str, model_name: str, *, all_decks: bool = False) -> str:
    note_query = f'note:"{escape_anki_query_value(model_name)}"'
    if all_decks or not deck_name:
        return note_query
    return f'deck:"{escape_anki_query_value(deck_name)}" {note_query}'


def _card_progress_for_notes(client: AnkiConnectClient, notes) -> dict:
    card_ids = sorted({card_id for note in notes for card_id in note.card_ids})
    if not card_ids:
        return {}
    return progress_from_cards_info(client.invoke("cardsInfo", {"cards": card_ids}) or [])


def _reviewed_notes(notes, progress_by_card: dict) -> list:
    return [
        note
        for note in notes
        if any(progress_by_card.get(card_id) and progress_by_card[card_id].reps > 0 for card_id in note.card_ids)
    ]


def _limited_notes(notes: list, limit: int | None) -> list:
    if limit is None:
        return notes
    return notes[: max(0, limit)]


def _filter_note_ids_for_words(
    client: AnkiConnectClient,
    note_ids: list[int],
    words: list[str],
) -> list[int]:
    if not note_ids:
        return []
    rows = client.invoke("notesInfo", {"notes": note_ids}) or []
    wanted = {_normalize_word(term) for word in words for term in _lookup_terms(word)}
    return [
        row["noteId"]
        for row in rows
        if isinstance(row.get("noteId"), int) and _note_matches_words(row, wanted)
    ]


def _lookup_terms(word: str) -> list[str]:
    return lookup_variants(word)


def _note_matches_words(row: dict, wanted: set[str]) -> bool:
    fields = row.get("fields") or {}
    values = [
        _field_value(fields, "Traditional"),
        _field_value(fields, "Simplified"),
        *split_alt_forms(_field_value(fields, "AltForms")),
    ]
    return any(_normalize_word(value) in wanted for value in values)


def _field_value(fields: dict, field_name: str) -> str:
    value = fields.get(field_name) or {}
    return str(value.get("value", "") if isinstance(value, dict) else value)


def _normalize_word(value: str) -> str:
    return value.strip().casefold()


if __name__ == "__main__":
    raise SystemExit(main())
