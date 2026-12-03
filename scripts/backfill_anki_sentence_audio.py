"""Background worker for slowly filling missing Anki sentence audio."""

from __future__ import annotations

import argparse
import os
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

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
from anki_builder_app.configuration.runtime import load_bot_config
from anki_builder_app.tools.missing_media_notes import find_missing_media_notes
from scripts import repair_anki_missing_media as repair


def main() -> int:
    """Run sentence-audio backfill batches until no targets remain or a limit is hit."""
    args = _parse_args()
    _load_env(args.env_file)
    config = load_bot_config()
    lock_path = Path(args.lock_file)

    with requests.Session() as session, _single_instance_lock(lock_path):
        return _run_backfill(args, config, RequestsHttpClient(session))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a throttled background backfill for missing SentenceAudio fields.",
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
    parser.add_argument("--include-suspended", action="store_true", help="Include suspended cards.")
    parser.add_argument("--reviewed-only", action="store_true", help="Only repair notes with review history.")
    parser.add_argument("--batch-size", type=int, default=10, help="Notes to repair per batch. Defaults to 10.")
    parser.add_argument("--sleep-seconds", type=int, default=300, help="Pause between batches. Defaults to 300.")
    parser.add_argument("--max-batches", type=int, default=0, help="0 means run until no targets remain.")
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
    parser.add_argument(
        "--lock-file",
        default=str(WORKSPACE_ROOT / "data" / "locks" / "sentence_audio_backfill.lock"),
        help="Lock file preventing multiple backfill workers.",
    )
    parser.add_argument("--force-refresh", action="store_true", help="Regenerate local MP3 cache files.")
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Allow chinese_tts edge_tts fallback. Defaults to strict IndexTTS-only generation.",
    )
    parser.add_argument("--no-sync", action="store_true", help="Skip sync before/after each batch.")
    parser.add_argument("--apply", action="store_true", help="Actually update Anki. Defaults to dry-run.")
    return parser.parse_args()


def _load_env(env_file: str) -> None:
    path = Path(env_file)
    if path.exists():
        load_dotenv(path, override=True)
    load_dotenv(WORKSPACE_ROOT / ".env", override=False)


def _run_backfill(
    args: argparse.Namespace,
    config,
    http_client: ExternalHttpClient,
) -> int:
    client = AnkiConnectClient(
        AnkiConnectSettings(
            args.anki_connect_url or config.anki_connect_url,
            config.anki_connect_timeout_seconds,
        ),
        http_client,
    )
    query = args.query or _default_query(
        args.deck or config.resolved_anki_lookup_deck_name,
        args.model or config.anki_model_name,
        all_decks=args.all_decks,
    )
    repair_args = _repair_args(args)
    batch_index = 0

    _log(f"starting sentence-audio backfill apply={args.apply} query={query!r}")
    while True:
        if args.max_batches and batch_index >= args.max_batches:
            _log(f"stopping after max batches: {args.max_batches}")
            return 0
        batch_index += 1
        repaired = _run_one_batch(client, query, repair_args, args)
        if not args.apply:
            _log("dry-run complete")
            return 0
        if repaired == 0:
            _log("no repair targets remain")
            return 0
        if args.max_batches and batch_index >= args.max_batches:
            continue
        _log(f"batch {batch_index} complete; sleeping {args.sleep_seconds}s")
        time.sleep(max(0, args.sleep_seconds))


def _run_one_batch(
    client: AnkiConnectClient,
    query: str,
    repair_args: SimpleNamespace,
    args: argparse.Namespace,
) -> int:
    if args.apply and not args.no_sync:
        repair._sync_or_raise(client, "before sentence-audio backfill batch")
    notes = repair._load_target_notes(client, query, repair_args)
    targets = find_missing_media_notes(notes, mode="sentence-audio")
    batch = targets[: max(0, args.batch_size)]
    _log(f"total targets={len(targets)} selected={len(batch)}")
    if not args.apply:
        for note in batch:
            _log(f"dry-run note={note.note_id} word={note.display_word}")
        return 0

    repaired_count = 0
    for note in batch:
        if repair._repair_note(client, note, repair_args):
            repaired_count += 1
    if repaired_count and not args.no_sync:
        repair._sync_or_raise(client, "after sentence-audio backfill batch")
    _log(f"repaired_count={repaired_count}")
    return repaired_count


def _repair_args(args: argparse.Namespace) -> SimpleNamespace:
    return SimpleNamespace(
        all_decks=args.all_decks,
        allow_fallback=args.allow_fallback,
        force_refresh=args.force_refresh,
        include_suspended=args.include_suspended,
        limit=args.batch_size,
        missing="sentence-audio",
        reviewed_only=args.reviewed_only,
        sentence_audio_dir=args.sentence_audio_dir,
        word=[],
        word_audio_dir=args.word_audio_dir,
    )


def _default_query(deck_name: str, model_name: str, *, all_decks: bool = False) -> str:
    note_query = f'note:"{escape_anki_query_value(model_name)}"'
    if all_decks or not deck_name:
        return note_query
    return f'deck:"{escape_anki_query_value(deck_name)}" {note_query}'


@contextmanager
def _single_instance_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise SystemExit(f"backfill lock already exists: {lock_path}") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"pid={os.getpid()}\nstarted={time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        yield
    finally:
        lock_path.unlink(missing_ok=True)


def _log(message: str) -> None:
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
