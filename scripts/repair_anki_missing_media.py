"""Repair missing word audio or sentence audio on existing Anki notes."""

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
from anki_builder_app.audio.chinese.pipeline import (
    WORD_AUDIO_PAD_SECONDS,
    ChineseAudioPipeline,
)
from anki_builder_app.audio.factory import (
    create_chinese_audio_pipeline,
    create_edge_tts_engine,
    create_index_tts_backend,
)
from anki_builder_app.libs.tts.edge_tts import EdgeTtsLibraryClient
from anki_builder_app.libs.tts import ffmpeg as convert_audio
from anki_builder_app.deck_content.candidate_helpers import split_alt_forms
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.languages.chinese import tones as chinese_tones
from anki_builder_app.languages.chinese.script import lookup_variants
from anki_builder_app.tools.missing_media_notes import (
    active_notes,
    find_missing_media_notes,
    media_notes_from_anki_info,
    progress_from_cards_info,
)


def main() -> int:
    """Repair missing media fields when --apply is provided."""
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    """Run the repair with an explicitly owned HTTP transport."""
    args = _parse_args()
    _load_env(args.env_file)
    app_config = load_app_config()
    edge_engine = create_edge_tts_engine(app_config.tts, EdgeTtsLibraryClient())
    audio_pipeline = create_chinese_audio_pipeline(
        app_config.tts,
        edge_engine,
        create_index_tts_backend(app_config.tts, http_client),
    )
    client = AnkiConnectClient(
        AnkiConnectSettings(
            args.anki_connect_url or app_config.bot.anki_connect_url,
            app_config.bot.anki_connect_timeout_seconds,
        ),
        http_client,
    )
    query = args.query or _default_query(
        args.deck or app_config.bot.resolved_anki_lookup_deck_name,
        args.model or app_config.bot.anki_model_name,
        all_decks=args.all_decks,
    )

    if args.apply and args.sync_before:
        _sync_or_raise(client, "before repair")
    notes = _load_target_notes(client, query, args)
    all_targets = find_missing_media_notes(notes, mode=args.missing)
    targets = all_targets[: args.limit] if args.limit is not None else all_targets
    print(f"Query: {query}")
    print(f"Total repair targets: {len(all_targets)}")
    print(f"Selected repair targets: {len(targets)}")
    if not args.apply:
        _print_dry_run(targets)
        print("Dry run only. Add --apply to generate audio and update empty fields.")
        return 0

    repaired = 0
    for note in targets:
        if _repair_note(client, note, args, audio_pipeline):
            repaired += 1
    if args.sync_after:
        _sync_or_raise(client, "after repair")
    print(f"Repaired notes: {repaired}")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fill empty Audio and/or SentenceAudio fields on existing Anki notes.",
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
        help="Restrict repair to notes matching a word, its simplified form, or AltForms. Repeatable.",
    )
    parser.add_argument(
        "--missing",
        choices=["any", "both", "audio", "sentence-audio"],
        default="any",
        help="Which empty media fields should qualify a note for repair.",
    )
    parser.add_argument("--include-suspended", action="store_true", help="Include suspended cards.")
    parser.add_argument("--reviewed-only", action="store_true", help="Only repair notes with review history.")
    parser.add_argument("--limit", type=int, help="Limit the number of notes repaired.")
    parser.add_argument(
        "--word-audio-dir",
        default=str(WORKSPACE_ROOT / "data" / "generated_audio" / "words"),
        help="Local output directory for generated word MP3 files.",
    )
    parser.add_argument(
        "--sentence-audio-dir",
        default=str(WORKSPACE_ROOT / "data" / "generated_audio" / "sentences"),
        help="Local output directory for generated sentence MP3 files.",
    )
    parser.add_argument("--force-refresh", action="store_true", help="Regenerate MP3 cache files.")
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Allow chinese_tts edge_tts fallback. Defaults to strict IndexTTS-only generation.",
    )
    parser.add_argument("--sync-before", action="store_true", help="Run Anki sync before applying repairs.")
    parser.add_argument("--sync-after", action="store_true", help="Run Anki sync after applying repairs.")
    parser.add_argument("--apply", action="store_true", help="Actually update Anki. Defaults to dry-run.")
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


def _load_target_notes(client: AnkiConnectClient, query: str, args: argparse.Namespace):
    note_ids = client.invoke("findNotes", {"query": query}) or []
    if args.word:
        note_ids = _filter_note_ids_for_words(client, note_ids, args.word)
    if not note_ids:
        return []

    rows = client.invoke("notesInfo", {"notes": note_ids}) or []
    notes = media_notes_from_anki_info(rows)
    progress = _card_progress_for_notes(client, notes)
    if not args.include_suspended:
        notes = active_notes(notes, progress)
    if args.reviewed_only:
        notes = _reviewed_notes(notes, progress)
    return notes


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


def _print_dry_run(notes) -> None:
    for note in notes:
        missing = []
        if note.missing_audio:
            missing.append("Audio")
        if note.missing_sentence_audio:
            missing.append("SentenceAudio")
        print(f"- note={note.note_id} word={note.display_word} missing={','.join(missing)}")


def _sync_or_raise(client: AnkiConnectClient, label: str) -> None:
    print(f"syncing {label}...", flush=True)
    client.sync_full()
    print(f"sync complete {label}", flush=True)


def _repair_note(
    client: AnkiConnectClient,
    note,
    args: argparse.Namespace,
    audio_pipeline: ChineseAudioPipeline,
) -> bool:
    updates: dict[str, str] = {}
    if note.missing_audio:
        audio = _generate_word_audio(note, args, audio_pipeline)
        if audio:
            client.store_media_path(audio[1], audio[1].name)
            updates["Audio"] = audio[0]
    if note.missing_sentence_audio:
        sentence_audio = _generate_sentence_audio(note, args, audio_pipeline)
        if sentence_audio:
            client.store_media_path(sentence_audio[1], sentence_audio[1].name)
            updates["SentenceAudio"] = sentence_audio[0]
    if not updates:
        print(f"skipped note={note.note_id} word={note.display_word}: no audio generated")
        return False
    client.update_note_fields(note.note_id, updates)
    print(f"updated note={note.note_id} word={note.display_word} fields={','.join(updates)}")
    return True


def _generate_word_audio(
    note,
    args: argparse.Namespace,
    audio_pipeline: ChineseAudioPipeline,
):
    term = note.traditional or note.simplified
    if not term:
        return None
    if not args.allow_fallback:
        return _strict_word_audio(term, note.pinyin, args, audio_pipeline)
    tag, path = audio_pipeline.synthesize_audio(
        term,
        note.pinyin,
        output_dir=args.word_audio_dir,
        force_refresh=args.force_refresh,
    )
    return (tag, path) if tag and path else None


def _generate_sentence_audio(
    note,
    args: argparse.Namespace,
    audio_pipeline: ChineseAudioPipeline,
):
    sentence = note.example
    if not sentence:
        return None
    if not args.allow_fallback:
        return _strict_sentence_audio(sentence, note, args, audio_pipeline)
    tag, path = audio_pipeline.synthesize_sentence(
        sentence,
        term=note.traditional or note.simplified,
        pinyin=note.pinyin,
        output_dir=args.sentence_audio_dir,
        force_refresh=args.force_refresh,
    )
    return (tag, path) if tag and path else None


def _strict_word_audio(
    term: str,
    pinyin: str,
    args: argparse.Namespace,
    audio_pipeline: ChineseAudioPipeline,
):
    output_dir = Path(args.word_audio_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_key = f"{term}|{pinyin}|pad={WORD_AUDIO_PAD_SECONDS}"
    basename = convert_audio.audio_basename(cache_key)
    local_path = output_dir / basename
    if local_path.exists() and local_path.stat().st_size > 0 and not args.force_refresh:
        return convert_audio.sound_tag(basename), local_path
    if args.force_refresh and local_path.exists():
        local_path.unlink(missing_ok=True)
    tts_input = chinese_tones.build_word_tts_input(term, pinyin)
    if not audio_pipeline.index_engine.synthesize_to_mp3(
        tts_input,
        local_path,
        ffmpeg_path=audio_pipeline.settings.ffmpeg_path,
        log_prefix="chinese_tts",
        pad_seconds=WORD_AUDIO_PAD_SECONDS,
        edge_fallback_enabled=False,
    ):
        raise RuntimeError(f"IndexTTS word audio failed for {term!r}; stopping before fallback")
    return convert_audio.sound_tag(basename), local_path


def _strict_sentence_audio(
    sentence: str,
    note,
    args: argparse.Namespace,
    audio_pipeline: ChineseAudioPipeline,
):
    output_dir = Path(args.sentence_audio_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    term = note.traditional or note.simplified
    cache_key = f"{sentence}|{term}|{note.pinyin}"
    basename = convert_audio.audio_basename(cache_key)
    local_path = output_dir / basename
    if local_path.exists() and local_path.stat().st_size > 0 and not args.force_refresh:
        return convert_audio.sound_tag(basename), local_path
    if args.force_refresh and local_path.exists():
        local_path.unlink(missing_ok=True)
    tts_input = chinese_tones.build_sentence_tts_input(sentence, term, note.pinyin)
    if not audio_pipeline.index_engine.synthesize_to_mp3(
        tts_input,
        local_path,
        ffmpeg_path=audio_pipeline.settings.ffmpeg_path,
        log_prefix="chinese_tts",
        pad_seconds=0,
        edge_fallback_enabled=False,
    ):
        raise RuntimeError(
            f"IndexTTS sentence audio failed for note={note.note_id} word={note.display_word!r}; "
            "stopping before fallback"
        )
    return convert_audio.sound_tag(basename), local_path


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
