"""Preview or repair stale Anki usage notes from Wiktionary."""

from __future__ import annotations

import argparse
import html
import re
from pathlib import Path
from typing import Iterable

from dotenv import load_dotenv
import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.libs.anki_connect import (
    AnkiConnectClient,
    AnkiConnectSettings,
    escape_anki_query_value,
)
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.dictionaries.wiktionary import (
    WiktionarySettings,
    WiktionaryUsageNoteSource,
)
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient


def main() -> int:
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    args = _parse_args()
    _load_env(args.env_file)
    app_config = load_app_config()
    config = app_config.bot
    wiktionary_source = WiktionaryUsageNoteSource(
        WiktionarySettings(
            cache_path=app_config.dictionary.wiktionary_cache_path,
            timeout_seconds=app_config.dictionary.wiktionary_timeout_seconds,
            user_agent=app_config.dictionary.wiktionary_user_agent,
        ),
        http_client,
    )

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

    print(f"Mode: {'APPLY' if args.apply else 'DRY RUN'}")
    print(f"Query: {query}")
    note_ids = client.invoke("findNotes", {"query": query}) or []
    print(f"Notes scanned: {len(note_ids)}")
    if not note_ids:
        return 0

    candidates: list[dict] = []
    for batch in _chunks(note_ids, args.batch_size):
        rows = client.invoke("notesInfo", {"notes": batch}) or []
        candidates.extend(_repair_candidates(rows, wiktionary_source))

    print(f"Repair candidates: {len(candidates)}")
    for candidate in candidates[: args.limit]:
        _print_candidate(candidate)
        if args.apply:
            client.update_note_fields(candidate["note_id"], {"Notes": html.escape(candidate["new_notes"])})
            print("  updated: Notes")

    hidden = len(candidates) - min(len(candidates), args.limit)
    if hidden > 0:
        print(f"... skipped {hidden} candidates due to --limit")

    if args.apply and args.sync and candidates:
        client.sync()
        print("Synced Anki.")

    if not args.apply and candidates:
        print("\nDry run only. Re-run with --apply to update the Notes field.")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Preview or update stale Anki usage notes from Wiktionary.",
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
    parser.add_argument("--batch-size", type=int, default=100, help="notesInfo batch size. Defaults to 100.")
    parser.add_argument("--limit", type=int, default=25, help="Maximum candidates to print/apply. Defaults to 25.")
    parser.add_argument("--apply", action="store_true", help="Update the Notes field. Defaults to dry-run preview.")
    parser.add_argument("--sync", action="store_true", help="Sync Anki after applying updates.")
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


def _chunks(values: list[int], size: int) -> Iterable[list[int]]:
    safe_size = max(1, size)
    for start in range(0, len(values), safe_size):
        yield values[start : start + safe_size]


def _repair_candidates(
    rows: list[dict],
    wiktionary_source: WiktionaryUsageNoteSource,
) -> list[dict]:
    candidates: list[dict] = []
    for row in rows:
        fields = row.get("fields") or {}
        note_id = int(row.get("noteId") or 0)
        term = _field_text(fields, "Traditional") or _field_text(fields, "Simplified")
        old_notes = _field_text(fields, "Notes")
        if not note_id or not term or not old_notes:
            continue

        new_notes = wiktionary_source.fetch_usage_notes(term)
        if not new_notes:
            continue
        if _plain_text(old_notes) == _plain_text(new_notes):
            continue

        candidates.append(
            {
                "note_id": note_id,
                "term": term,
                "old_notes": old_notes,
                "new_notes": new_notes,
            }
        )
    return candidates


def _field_text(fields: dict, name: str) -> str:
    value = fields.get(name) or {}
    if isinstance(value, dict):
        return str(value.get("value") or "").strip()
    return str(value).strip()


def _plain_text(value: str) -> str:
    text = html.unescape(value)
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _print_candidate(candidate: dict) -> None:
    print(f"\n- note {candidate['note_id']}  {candidate['term']}")
    print(f"  old: {_plain_text(candidate['old_notes'])[:400]}")
    print(f"  new: {_plain_text(candidate['new_notes'])[:400]}")


if __name__ == "__main__":
    raise SystemExit(main())
