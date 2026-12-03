"""Read-only audit for Anki notes with populated usage notes."""

from __future__ import annotations

import argparse
import html
import re
from dataclasses import dataclass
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


@dataclass(slots=True)
class UsageNoteAuditRow:
    note_id: int
    traditional: str
    simplified: str
    notes: str
    issues: list[str]
    refetched_notes: str = ""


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
    print(f"Query: {query}")
    note_ids = client.invoke("findNotes", {"query": query}) or []
    print(f"Notes scanned: {len(note_ids)}")
    if not note_ids:
        return 0

    rows: list[UsageNoteAuditRow] = []
    for batch in _chunks(note_ids, args.batch_size):
        rows.extend(_rows_from_notes_info(client.invoke("notesInfo", {"notes": batch}) or []))

    with_notes = [row for row in rows if row.notes.strip()]
    if args.refetch:
        _refetch_usage_notes(with_notes, wiktionary_source)
    suspicious = [row for row in with_notes if row.issues]

    print(f"Notes with usage notes: {len(with_notes)}")
    print(f"Suspicious usage notes: {len(suspicious)}")

    if args.show == "all":
        display_rows = with_notes
    elif args.show == "sample":
        display_rows = with_notes[: args.limit]
    else:
        display_rows = suspicious

    if args.show != "sample":
        display_rows = display_rows[: args.limit]

    for row in display_rows:
        _print_row(row)

    hidden = (len(suspicious) if args.show == "suspicious" else len(with_notes)) - len(display_rows)
    if hidden > 0:
        print(f"... truncated {hidden} more rows")

    return 1 if suspicious and args.fail_on_suspicious else 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only scanner for populated Anki usage notes.",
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
    parser.add_argument("--limit", type=int, default=25, help="Maximum rows to print. Defaults to 25.")
    parser.add_argument(
        "--show",
        choices=["suspicious", "sample", "all"],
        default="suspicious",
        help="Rows to print. Defaults to suspicious.",
    )
    parser.add_argument(
        "--fail-on-suspicious",
        action="store_true",
        help="Exit 1 when suspicious notes are found.",
    )
    parser.add_argument(
        "--refetch",
        action="store_true",
        help="Refetch Wiktionary notes for populated rows and flag changed replacements. Read-only.",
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


def _chunks(values: list[int], size: int) -> Iterable[list[int]]:
    safe_size = max(1, size)
    for start in range(0, len(values), safe_size):
        yield values[start : start + safe_size]


def _rows_from_notes_info(rows: list[dict]) -> list[UsageNoteAuditRow]:
    output: list[UsageNoteAuditRow] = []
    for row in rows:
        fields = row.get("fields") or {}
        notes = _field_text(fields, "Notes")
        output.append(
            UsageNoteAuditRow(
                note_id=int(row.get("noteId") or 0),
                traditional=_field_text(fields, "Traditional"),
                simplified=_field_text(fields, "Simplified"),
                notes=notes,
                issues=_usage_note_issues(notes),
            )
        )
    return output


def _field_text(fields: dict, name: str) -> str:
    value = fields.get(name) or {}
    if isinstance(value, dict):
        return str(value.get("value") or "").strip()
    return str(value).strip()


def _usage_note_issues(notes_html: str) -> list[str]:
    text = _plain_text(notes_html)
    issues: list[str] = []
    if "{{" in text or "}}" in text:
        issues.append("wikitemplate leaked")
    if re.search(r"\bdifference between\s+(?:and\b|and\s*,|,\s*and\b)", text, re.IGNORECASE):
        issues.append("missing compared term")
    if re.search(r"\bsee the entry\s*\.", text, re.IGNORECASE):
        issues.append("missing referenced entry")
    if re.search(r"\bbetween\s+and\s+", text, re.IGNORECASE):
        issues.append("empty between/and slot")
    return issues


def _refetch_usage_notes(
    rows: list[UsageNoteAuditRow],
    wiktionary_source: WiktionaryUsageNoteSource,
) -> None:
    for row in rows:
        term = row.traditional or row.simplified
        if not term:
            continue
        refetched = wiktionary_source.fetch_usage_notes(term)
        row.refetched_notes = refetched
        if not refetched:
            continue
        if _plain_text(row.notes) != _plain_text(refetched):
            row.issues.append("refetch differs")


def _plain_text(value: str) -> str:
    text = html.unescape(value)
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _print_row(row: UsageNoteAuditRow) -> None:
    term = row.traditional or row.simplified or "(missing term)"
    issue_text = ", ".join(row.issues) if row.issues else "ok"
    print(f"\n- note {row.note_id}  {term}  [{issue_text}]")
    print(f"  {_plain_text(row.notes)[:300]}")
    if row.refetched_notes and _plain_text(row.notes) != _plain_text(row.refetched_notes):
        print(f"  refetch: {_plain_text(row.refetched_notes)[:300]}")


if __name__ == "__main__":
    raise SystemExit(main())
