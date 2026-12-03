"""Diagnose corpus candidate sense matches for any Anki word."""

from __future__ import annotations

import argparse
import html
import time
from pathlib import Path

from dotenv import load_dotenv
import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.libs.anki_connect import (
    AnkiConnectClient,
    AnkiConnectSettings,
    escape_anki_query_value,
)
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.examples.sense_matcher import (
    DEFAULT_ACCEPT_THRESHOLD,
)
from anki_builder_app.languages.chinese.script import lookup_variants
from anki_builder_app.languages.chinese.text import strip_html_for_tts
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient
from scripts.repair_llm_examples import (
    CandidateExample,
    LlmExampleNote,
    ReplacementCandidateConfig,
    _corpus_candidates,
    _replacement_candidate_config,
    _replacement_candidates,
    _sense_match_accepts,
)


def main() -> int:
    """Run sense-match diagnostics for one word."""
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    """Run the diagnostic with an explicitly owned HTTP transport."""
    args = _parse_args()
    _load_env(args.env_file)
    app_config = load_app_config()
    config = app_config.bot
    replacement_config = _replacement_candidate_config(
        app_config,
        http_client,
        sense_model=args.sense_model,
    )
    client = AnkiConnectClient(
        AnkiConnectSettings(
            args.anki_connect_url or config.anki_connect_url,
            config.anki_connect_timeout_seconds,
        ),
        http_client,
    )
    notes = _find_notes(
        client,
        args.word,
        args,
        config.anki_model_name,
        config.resolved_anki_lookup_deck_name,
    )
    if not notes:
        print(f"No matching Anki notes found for {args.word!r}.")
        return 1

    for note in notes:
        _diagnose_note(note, replacement_config, args)
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Judge corpus examples against an Anki card definition.")
    parser.add_argument("--word", required=True, help="Word to diagnose.")
    parser.add_argument("--env-file", default=str(WORKSPACE_ROOT / ".env.prod"))
    parser.add_argument("--anki-connect-url", help="AnkiConnect URL. Defaults to env config.")
    parser.add_argument("--model", help="Override note type. Defaults to ANKI_MODEL_NAME from env.")
    parser.add_argument("--deck", help="Deck name. Defaults to ANKI_LOOKUP_DECK_NAME, then ANKI_DECK_NAME.")
    parser.add_argument("--all-decks", action="store_true", help="Search the note type across all decks.")
    parser.add_argument("--pos", help="Optional POS filter when multiple cards match.")
    parser.add_argument("--sense-model", default="", help="Override the configured Ollama sense-match model.")
    parser.add_argument("--limit", type=int, default=5, help="Candidates to judge per note.")
    parser.add_argument(
        "--candidate-source",
        choices=["all", "corpus"],
        default="all",
        help="Candidate source set. Defaults to corpus plus Tatoeba best fallback.",
    )
    parser.add_argument("--sense-threshold", type=float, default=DEFAULT_ACCEPT_THRESHOLD)
    return parser.parse_args()


def _load_env(env_file: str) -> None:
    path = Path(env_file)
    if path.exists():
        load_dotenv(path, override=True)
    load_dotenv(WORKSPACE_ROOT / ".env", override=False)


def _find_notes(
    client: AnkiConnectClient,
    word: str,
    args: argparse.Namespace,
    default_model_name: str,
    default_deck_name: str,
) -> list[LlmExampleNote]:
    model_name = args.model or default_model_name
    deck_name = args.deck or default_deck_name
    note_ids: list[int] = []
    for lookup_term in _lookup_terms(word):
        for field_name in ["Traditional", "Simplified", "AltForms"]:
            deck_part = "" if args.all_decks or not deck_name else f'deck:"{escape_anki_query_value(deck_name)}" '
            query = (
                f'{deck_part}note:"{escape_anki_query_value(model_name)}" '
                f'{field_name}:"{escape_anki_query_value(lookup_term)}"'
            )
            note_ids.extend(client.invoke("findNotes", {"query": query}) or [])
    note_ids = list(dict.fromkeys(note_ids))
    if not note_ids:
        return []
    rows = client.invoke("notesInfo", {"notes": note_ids}) or []
    notes = [_note_from_row(row) for row in rows]
    notes = [note for note in notes if note is not None]
    if args.pos:
        notes = [note for note in notes if note.pos.casefold() == args.pos.casefold()]
    return notes


def _lookup_terms(word: str) -> list[str]:
    return lookup_variants(word)


def _note_from_row(row: dict) -> LlmExampleNote | None:
    note_id = row.get("noteId")
    if not isinstance(note_id, int):
        return None
    fields = _fields_from_row(row)
    return LlmExampleNote(
        note_id=note_id,
        card_ids=tuple(card_id for card_id in row.get("cards", []) if isinstance(card_id, int)),
        traditional=_clean(fields.get("Traditional", "")),
        simplified=_clean(fields.get("Simplified", "")),
        pos=_clean(fields.get("POS", "")),
        pinyin=_clean(fields.get("Pinyin", "")),
        definition=_clean(fields.get("Definition", "")),
        example_frag=str(fields.get("ExampleFrag", "")),
        example_source=_clean(fields.get("ExampleSource", "")),
        example_flag=_clean(fields.get("ExampleFlag", "")),
        sentence_audio=str(fields.get("SentenceAudio", "")),
        alt_forms=tuple(),
        reps=0,
        lapses=0,
    )


def _fields_from_row(row: dict) -> dict[str, str]:
    raw_fields = row.get("fields") or {}
    return {
        key: str(value.get("value", "") if isinstance(value, dict) else value)
        for key, value in raw_fields.items()
    }


def _clean(value: str) -> str:
    return strip_html_for_tts(html.unescape(str(value))).strip()


def _diagnose_note(
    note: LlmExampleNote,
    replacement_config: ReplacementCandidateConfig,
    args: argparse.Namespace,
) -> None:
    print("\n" + "=" * 80)
    print(f"note={note.note_id} word={note.display_word} simp={note.simplified} pos={note.pos or '-'}")
    print(f"pinyin={note.pinyin or '-'}")
    print(f"definition={note.definition or '-'}")
    print(f"current_example={strip_html_for_tts(note.example_frag) or '-'}")
    candidates = _candidates(note, replacement_config, args)
    print(f"candidates={len(candidates)}")
    if not candidates:
        return
    accepted_fallback: CandidateExample | None = None
    for index, candidate in enumerate(candidates, start=1):
        start = time.perf_counter()
        result = replacement_config.sense_matcher.judge(
            term=note.traditional or note.display_word,
            simplified=note.simplified,
            pos=note.pos,
            pinyin=note.pinyin,
            definition=note.definition,
            sentence=candidate.text,
            source=candidate.source,
        )
        elapsed = time.perf_counter() - start
        accepted = _sense_match_accepts(result, args.sense_threshold)
        print(
            f"\n{index}. source={candidate.flag or candidate.source} ref={candidate.ref or '-'} "
            f"score={candidate.score:.3f}"
        )
        print(candidate.text)
        print(
            f"decision={result.decision} accepted={accepted} confidence={result.confidence:.2f} "
            f"seconds={elapsed:.1f} matched_defs={list(result.matched_definition_numbers)}"
        )
        print(f"reason={result.reason}")
        if accepted and 1 in result.matched_definition_numbers:
            print("selection=primary-definition match")
            return
        if accepted and accepted_fallback is None:
            accepted_fallback = candidate
    if accepted_fallback:
        print("\nselection=fallback accepted non-primary definition")
    else:
        print("\nselection=no accepted candidate")


def _candidates(
    note: LlmExampleNote,
    replacement_config: ReplacementCandidateConfig,
    args: argparse.Namespace,
) -> list[CandidateExample]:
    if args.candidate_source == "corpus":
        return _corpus_candidates(note, limit=args.limit, replacement_config=replacement_config)
    return _replacement_candidates(note, limit=args.limit, replacement_config=replacement_config)


if __name__ == "__main__":
    raise SystemExit(main())
