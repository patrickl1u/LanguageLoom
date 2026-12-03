"""Replace LLM-generated examples on Anki notes with corpus/Tatoeba examples."""

from __future__ import annotations

import argparse
import html
import os
import time
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.libs.anki_connect import (
    AnkiConnectClient,
    AnkiConnectSettings,
    escape_anki_query_value,
)
from anki_builder_app.audio.chinese.pipeline import ChineseAudioPipeline
from anki_builder_app.audio.factory import (
    create_chinese_audio_pipeline,
    create_edge_tts_engine,
    create_index_tts_backend,
)
from anki_builder_app.libs.tts.edge_tts import EdgeTtsLibraryClient
from anki_builder_app.libs.tts import ffmpeg as convert_audio
from anki_builder_app.deck_content.candidate_helpers import split_alt_forms
from anki_builder_app.configuration.runtime import AppConfig, load_app_config
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
)
from anki_builder_app.content.examples.factory import (
    create_configured_sense_matcher,
    create_configured_tatoeba_source,
)
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.kaikki import ChineseKaikkiSource, KaikkiSettings
from anki_builder_app.content.dictionaries.unihan import UnihanSettings, UnihanSource
from anki_builder_app.content.dictionaries.wiktionary import (
    WiktionarySettings,
    WiktionaryUsageNoteSource,
)
from anki_builder_app.content.examples.sense_matcher import (
    DEFAULT_ACCEPT_THRESHOLD,
    SenseMatchResult,
    OllamaSenseMatcher,
)
from anki_builder_app.languages.chinese import tones as chinese_tones
from anki_builder_app.languages.chinese.formatting import bold_term_in_example
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.languages.chinese.script import lookup_variants
from anki_builder_app.languages.chinese.text import strip_html_for_tts
from anki_builder_app.tools.missing_media_notes import progress_from_cards_info
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient


SOURCE_CORPUS = "corpus"
SOURCE_TATOEBA = "tatoeba"
SOURCE_LLM = "llm"
LLM_GENERATED_FLAG = "LLM-generated"
MAX_INDEXED_CORPUS_CANDIDATES = 30
DEFAULT_MAX_SENSE_CANDIDATES = 8


@dataclass(frozen=True)
class LlmExampleNote:
    """One Anki note whose example came from an LLM."""

    note_id: int
    card_ids: tuple[int, ...]
    traditional: str
    simplified: str
    pos: str
    pinyin: str
    definition: str
    example_frag: str
    example_source: str
    example_flag: str
    sentence_audio: str
    alt_forms: tuple[str, ...]
    reps: int
    lapses: int

    @property
    def display_word(self) -> str:
        """Return the best visible word label for this note."""
        return self.traditional or self.simplified or str(self.note_id)

    @property
    def reviewed(self) -> bool:
        """Return whether any card for this note has review history."""
        return self.reps > 0


@dataclass(frozen=True)
class ReplacementExample:
    """Replacement example fields and generated sentence audio."""

    text: str
    example_html: str
    example_source: str
    example_flag: str
    sentence_audio_field: str
    sentence_audio_path: Path
    sense_match: SenseMatchResult | None = None


@dataclass(frozen=True)
class CandidateExample:
    """One candidate replacement sentence before audio generation."""

    text: str
    source: str
    flag: str
    ref: str = ""
    score: float = 0.0


@dataclass(frozen=True)
class ReplacementCandidateConfig:
    """Explicit content dependencies for replacement discovery."""

    sources: tuple[tuple[Path, type[IndexedCorpusSearcher]], ...]
    search_settings: CorpusSearchSettings
    language_pack: ChineseLanguagePack
    tatoeba_source: TatoebaExampleSource
    sense_matcher: OllamaSenseMatcher


def main() -> int:
    """Find and optionally repair LLM-generated examples in batches."""
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    """Run the repair with an explicitly owned HTTP transport."""
    args = _parse_args()
    if args.reviewed_only and args.unreviewed_only:
        raise SystemExit("--reviewed-only and --unreviewed-only cannot be used together")
    _load_env(args.env_file)
    app_config = load_app_config()
    replacement_config = _replacement_candidate_config(
        app_config,
        http_client,
        sense_model=args.sense_model,
    )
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

    notes = _load_llm_example_notes(client, query, args)
    notes = _prioritized_notes(
        notes,
        reviewed_only=args.reviewed_only,
        unreviewed_only=args.unreviewed_only,
    )
    print(f"Query: {query}")
    print(f"LLM-example notes found: {len(notes)}")

    if not args.apply:
        _dry_run(notes, args, replacement_config)
        print("Dry run only. Add --apply to update ExampleFrag, ExampleFlag, ExampleSource, and SentenceAudio.")
        return 0

    repaired = _run_batches(client, notes, args, replacement_config, audio_pipeline)
    print(f"Repaired notes: {repaired}")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Replace LLM-generated examples with corpus/Tatoeba examples and regenerated sentence audio.",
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
    parser.add_argument("--word", action="append", default=[], help="Restrict repair to word(s). Repeatable.")
    parser.add_argument("--reviewed-only", action="store_true", help="Only repair notes with review history.")
    parser.add_argument("--unreviewed-only", action="store_true", help="Only repair notes without review history.")
    parser.add_argument("--include-suspended", action="store_true", help="Include suspended cards.")
    parser.add_argument("--limit", type=int, help="Limit selected notes after prioritization.")
    parser.add_argument("--batch-size", type=int, default=10, help="Notes to update per batch.")
    parser.add_argument("--max-batches", type=int, help="Maximum batches to apply.")
    parser.add_argument("--sleep-seconds", type=int, default=0, help="Sleep between applied batches.")
    parser.add_argument(
        "--sentence-audio-dir",
        default=str(WORKSPACE_ROOT / "data" / "generated_audio" / "sentences"),
        help="Local output directory for generated sentence MP3 files.",
    )
    parser.add_argument("--force-refresh", action="store_true", help="Regenerate MP3 cache files.")
    parser.add_argument("--sense-check", action="store_true", help="Require qwen3 sense-match approval.")
    parser.add_argument(
        "--sense-model",
        default="qwen3:14b",
        help="Ollama model for sense matching. Defaults to qwen3:14b.",
    )
    parser.add_argument(
        "--sense-threshold",
        type=float,
        default=DEFAULT_ACCEPT_THRESHOLD,
        help=f"Minimum confidence for auto-accept. Defaults to {DEFAULT_ACCEPT_THRESHOLD}.",
    )
    parser.add_argument(
        "--max-sense-candidates",
        type=int,
        default=DEFAULT_MAX_SENSE_CANDIDATES,
        help=f"Maximum replacement candidates to judge per note. Defaults to {DEFAULT_MAX_SENSE_CANDIDATES}.",
    )
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Allow chinese_tts edge_tts fallback. Defaults to strict IndexTTS-only generation.",
    )
    parser.add_argument("--sync-before", action="store_true", help="Run Anki sync before each applied batch.")
    parser.add_argument("--sync-after", action="store_true", help="Run Anki sync after each applied batch.")
    parser.add_argument("--apply", action="store_true", help="Actually update Anki. Defaults to dry-run.")
    return parser.parse_args()


def _load_env(env_file: str) -> None:
    path = Path(env_file)
    if path.exists():
        load_dotenv(path, override=True)
    load_dotenv(WORKSPACE_ROOT / ".env", override=False)


def _default_query(deck_name: str, model_name: str, *, all_decks: bool = False) -> str:
    note_query = f'note:"{escape_anki_query_value(model_name)}" ExampleSource:"{SOURCE_LLM}"'
    if all_decks or not deck_name:
        return note_query
    return f'deck:"{escape_anki_query_value(deck_name)}" {note_query}'


def _load_llm_example_notes(
    client: AnkiConnectClient,
    query: str,
    args: argparse.Namespace,
) -> list[LlmExampleNote]:
    note_ids = client.invoke("findNotes", {"query": query}) or []
    if not note_ids:
        return []
    rows = client.invoke("notesInfo", {"notes": note_ids}) or []
    progress = _card_progress_for_rows(client, rows)
    notes = [_note_from_row(row, progress) for row in rows]
    notes = [note for note in notes if note is not None and _is_llm_example_note(note)]
    if not args.include_suspended:
        notes = [note for note in notes if _has_active_card(note, progress)]
    if args.word:
        wanted = {_normalize_word(term) for word in args.word for term in _lookup_terms(word)}
        notes = [note for note in notes if _note_matches_words(note, wanted)]
    return notes


def _card_progress_for_rows(client: AnkiConnectClient, rows: list[dict]) -> dict:
    card_ids = sorted({card_id for row in rows for card_id in row.get("cards", []) if isinstance(card_id, int)})
    if not card_ids:
        return {}
    return progress_from_cards_info(client.invoke("cardsInfo", {"cards": card_ids}) or [])


def _note_from_row(row: dict, progress: dict) -> LlmExampleNote | None:
    note_id = row.get("noteId")
    if not isinstance(note_id, int):
        return None
    fields = _fields_from_row(row)
    card_ids = tuple(card_id for card_id in row.get("cards", []) if isinstance(card_id, int))
    reps = sum(progress[card_id].reps for card_id in card_ids if card_id in progress)
    lapses = sum(progress[card_id].lapses for card_id in card_ids if card_id in progress)
    return LlmExampleNote(
        note_id=note_id,
        card_ids=card_ids,
        traditional=_clean(fields.get("Traditional", "")),
        simplified=_clean(fields.get("Simplified", "")),
        pos=_clean(fields.get("POS", "")),
        pinyin=_clean(fields.get("Pinyin", "")),
        definition=_clean(fields.get("Definition", "")),
        example_frag=str(fields.get("ExampleFrag", "")),
        example_source=_clean(fields.get("ExampleSource", "")),
        example_flag=_clean(fields.get("ExampleFlag", "")),
        sentence_audio=str(fields.get("SentenceAudio", "")),
        alt_forms=tuple(split_alt_forms(str(fields.get("AltForms", "")))),
        reps=reps,
        lapses=lapses,
    )


def _fields_from_row(row: dict) -> dict[str, str]:
    raw_fields = row.get("fields") or {}
    return {
        key: str(value.get("value", "") if isinstance(value, dict) else value)
        for key, value in raw_fields.items()
    }


def _clean(value: str) -> str:
    return strip_html_for_tts(html.unescape(str(value))).strip()


def _is_llm_example_note(note: LlmExampleNote) -> bool:
    return note.example_source.casefold() == SOURCE_LLM or LLM_GENERATED_FLAG.casefold() in note.example_flag.casefold()


def _has_active_card(note: LlmExampleNote, progress: dict) -> bool:
    return any(progress.get(card_id) is None or progress[card_id].queue != -1 for card_id in note.card_ids)


def _note_matches_words(note: LlmExampleNote, wanted: set[str]) -> bool:
    values = [note.traditional, note.simplified, *note.alt_forms]
    return any(_normalize_word(value) in wanted for value in values)


def _lookup_terms(word: str) -> list[str]:
    return lookup_variants(word)


def _normalize_word(value: str) -> str:
    return html.unescape(str(value)).strip().casefold()


def _prioritized_notes(
    notes: list[LlmExampleNote],
    *,
    reviewed_only: bool,
    unreviewed_only: bool = False,
) -> list[LlmExampleNote]:
    if reviewed_only:
        selected = [note for note in notes if note.reviewed]
    elif unreviewed_only:
        selected = [note for note in notes if not note.reviewed]
    else:
        selected = list(notes)
    return sorted(selected, key=lambda note: (not note.reviewed, -note.lapses, -note.reps, note.display_word))


def _dry_run(
    notes: list[LlmExampleNote],
    args: argparse.Namespace,
    replacement_config: ReplacementCandidateConfig,
) -> None:
    selected = notes[: args.limit] if args.limit is not None else notes
    print(f"Selected notes: {len(selected)}")
    for note in selected:
        line = (
            f"- note={note.note_id} word={note.display_word} pos={note.pos or '-'} "
            f"reps={note.reps} lapses={note.lapses} source={note.example_source} flag={note.example_flag or '-'}"
        )
        if args.sense_check:
            replacement = _find_accepted_candidate(note, args, replacement_config)
            if replacement is None:
                print(f"{line} replacement=NONE")
                continue
            print(
                f"{line} replacement_source={replacement.source} replacement_flag={replacement.flag or '-'} "
                f"text={replacement.text} ref={replacement.ref or '-'}"
            )
            continue
        print(line)


def _run_batches(
    client: AnkiConnectClient,
    notes: list[LlmExampleNote],
    args: argparse.Namespace,
    replacement_config: ReplacementCandidateConfig,
    audio_pipeline: ChineseAudioPipeline,
) -> int:
    selected = notes[: args.limit] if args.limit is not None else notes
    repaired = 0
    batch_number = 0
    while selected:
        if args.max_batches is not None and batch_number >= args.max_batches:
            break
        batch_number += 1
        batch = selected[: args.batch_size]
        selected = selected[args.batch_size :]
        print(f"\nBatch {batch_number}: notes={len(batch)} remaining={len(selected)}")
        if args.sync_before:
            _sync_or_raise(client, f"before batch {batch_number}")
        for note in batch:
            replacement = _replacement_for_note(
                note,
                args,
                replacement_config,
                audio_pipeline,
            )
            if replacement is None:
                print(f"skipped note={note.note_id} word={note.display_word}: no non-LLM example found")
                continue
            _apply_replacement(client, note, replacement)
            repaired += 1
        if args.sync_after:
            _sync_or_raise(client, f"after batch {batch_number}")
        if selected and args.sleep_seconds > 0:
            print(f"sleeping {args.sleep_seconds}s...")
            time.sleep(args.sleep_seconds)
    return repaired


def _replacement_for_note(
    note: LlmExampleNote,
    args: argparse.Namespace,
    replacement_config: ReplacementCandidateConfig,
    audio_pipeline: ChineseAudioPipeline,
) -> ReplacementExample | None:
    candidate = _find_accepted_candidate(note, args, replacement_config)
    if candidate is None:
        return None
    example_html = bold_term_in_example(
        html.escape(candidate.text),
        html.escape(note.traditional),
        html.escape(note.simplified),
    )
    audio = _generate_sentence_audio(candidate.text, note, args, audio_pipeline)
    if audio is None:
        return None
    return ReplacementExample(
        text=candidate.text,
        example_html=example_html,
        example_source=candidate.source,
        example_flag=candidate.flag,
        sentence_audio_field=audio[0],
        sentence_audio_path=audio[1],
        sense_match=None,
    )


def _find_accepted_candidate(
    note: LlmExampleNote,
    args: argparse.Namespace,
    replacement_config: ReplacementCandidateConfig,
) -> CandidateExample | None:
    candidates = _replacement_candidates(
        note,
        limit=args.max_sense_candidates,
        replacement_config=replacement_config,
    )
    if not candidates:
        return None
    if not args.sense_check:
        return candidates[0]
    accepted_fallback: CandidateExample | None = None
    for index, candidate in enumerate(candidates, start=1):
        try:
            start = time.perf_counter()
            sense_match = _sense_match(
                note,
                candidate.text,
                candidate.source,
                replacement_config.sense_matcher,
            )
            elapsed = time.perf_counter() - start
        except Exception as exc:
            print(
                f"  [sense] note={note.note_id} candidate={index} source={candidate.flag or candidate.source} "
                f"ERROR {exc}"
            )
            continue
        print(
            f"  [sense] note={note.note_id} candidate={index} source={candidate.flag or candidate.source} "
            f"decision={sense_match.decision} confidence={sense_match.confidence:.2f} seconds={elapsed:.1f} "
            f"matched_defs={list(sense_match.matched_definition_numbers)} "
            f"reason={sense_match.reason}"
        )
        if _sense_match_accepts(sense_match, args.sense_threshold):
            if 1 in sense_match.matched_definition_numbers:
                return candidate
            if accepted_fallback is None:
                accepted_fallback = candidate
    return accepted_fallback


def _sense_match(
    note: LlmExampleNote,
    example: str,
    source: str,
    matcher: OllamaSenseMatcher,
) -> SenseMatchResult:
    return matcher.judge(
        term=note.traditional or note.display_word,
        simplified=note.simplified,
        pos=note.pos,
        pinyin=note.pinyin,
        definition=_definition_for_note(note),
        sentence=example,
        source=source,
    )


def _sense_match_accepts(result: SenseMatchResult, threshold: float) -> bool:
    return (
        result.decision == "accept"
        and result.confidence >= threshold
        and result.sense_score >= 0.85
        and result.pos_score >= 0.75
        and result.usefulness_score >= 0.65
    )


def _definition_for_note(note: LlmExampleNote) -> str:
    return note.definition


def _replacement_candidates(
    note: LlmExampleNote,
    *,
    limit: int,
    replacement_config: ReplacementCandidateConfig,
) -> list[CandidateExample]:
    candidates = _corpus_candidates(note, limit=limit, replacement_config=replacement_config)
    if len(candidates) >= limit:
        return candidates[:limit]
    cache_scope = _tatoeba_cache_scope()
    tatoeba = (
        (
            note.simplified
            and replacement_config.tatoeba_source.fetch_best_example(
                note.simplified,
                note.pos,
                cache_scope=cache_scope,
                language_code="cmn",
            )
        )
        or replacement_config.tatoeba_source.fetch_best_example(
            note.traditional or note.display_word,
            note.pos,
            cache_scope=cache_scope,
            language_code="cmn",
        )
    )
    if tatoeba:
        candidates.append(CandidateExample(text=str(tatoeba["text"]), source=SOURCE_TATOEBA, flag=""))
    return candidates[:limit]


def _tatoeba_cache_scope() -> str:
    profile_id = os.getenv("STUDY_PROFILE_ID", "default-chinese").strip() or "default-chinese"
    return "||".join(
        (
            f"profile:{profile_id}",
            "language:chinese",
            "template:chinese-vocab-v1",
        )
    )


def _corpus_candidates(
    note: LlmExampleNote,
    *,
    limit: int,
    replacement_config: ReplacementCandidateConfig,
) -> list[CandidateExample]:
    try:
        from anki_builder_app.content.corpora.hanlp_filter import sentence_has_valid_term
    except Exception as exc:
        print(f"  [examples] corpus lookup failed for note={note.note_id}: {exc}")
        return []

    candidates: list[CandidateExample] = []
    seen: set[str] = set()
    terms = replacement_config.language_pack.example_lookup_terms(
        note.traditional,
        note.simplified,
        note.display_word,
    )
    for index_path, searcher_cls in replacement_config.sources:
        if not index_path.exists():
            continue
        try:
            searcher = searcher_cls(
                str(index_path),
                replacement_config.search_settings,
            )
            for lookup_term in terms:
                matches = searcher.search(lookup_term, limit=MAX_INDEXED_CORPUS_CANDIDATES)
                for match in matches:
                    if match.zh in seen:
                        continue
                    if not sentence_has_valid_term(match.zh, lookup_term, card_pos=note.pos):
                        continue
                    seen.add(match.zh)
                    candidates.append(
                        CandidateExample(
                            text=match.zh,
                            source=SOURCE_CORPUS,
                            flag=str(getattr(match, "source", "") or ""),
                            ref=str(getattr(match.example, "ref", "") or ""),
                            score=float(getattr(match, "score", 0.0) or 0.0),
                        )
                    )
                    if len(candidates) >= limit:
                        return candidates
        except Exception as exc:
            print(f"  [examples] corpus search failed ({index_path}): {exc}")
    return candidates


def _replacement_candidate_config(
    config: AppConfig,
    http_client: ExternalHttpClient,
    *,
    sense_model: str,
) -> ReplacementCandidateConfig:
    return ReplacementCandidateConfig(
        sources=(
            (config.corpus.general_index_path, IndexedCorpusSearcher),
            (config.corpus.literary_index_path, IndexedCorpusSearcher),
            (config.corpus.zhwiki_index_path, ChineseOnlyIndexedCorpusSearcher),
        ),
        search_settings=CorpusSearchSettings(
            candidate_limit=config.corpus.candidate_limit,
            query_timeout_seconds=config.corpus.query_timeout_seconds,
            parallelism=config.corpus.parallelism,
            debug=config.corpus.debug,
        ),
        language_pack=ChineseLanguagePack(
            ChineseKaikkiSource(
                KaikkiSettings(
                    verify_ssl=config.dictionary.kaikki_verify_ssl,
                    timeout_seconds=config.dictionary.kaikki_timeout_seconds,
                ),
                http_client,
            ),
            CedictSource(config.dictionary.cedict_path),
            UnihanSource(
                UnihanSettings(
                    zip_path=config.dictionary.unihan_zip_path,
                    download_timeout_seconds=config.dictionary.unihan_download_timeout_seconds,
                ),
                http_client,
            ),
            WiktionaryUsageNoteSource(
                WiktionarySettings(
                    cache_path=config.dictionary.wiktionary_cache_path,
                    timeout_seconds=config.dictionary.wiktionary_timeout_seconds,
                    user_agent=config.dictionary.wiktionary_user_agent,
                ),
                http_client,
            ),
        ),
        tatoeba_source=create_configured_tatoeba_source(config.tatoeba, http_client),
        sense_matcher=create_configured_sense_matcher(
            config.sense_match,
            http_client,
            model=sense_model,
        ),
    )


def _generate_sentence_audio(
    sentence: str,
    note: LlmExampleNote,
    args: argparse.Namespace,
    audio_pipeline: ChineseAudioPipeline,
) -> tuple[str, Path] | None:
    if args.allow_fallback:
        tag, path = audio_pipeline.synthesize_sentence(
            sentence,
            term=note.traditional or note.simplified,
            pinyin=note.pinyin,
            output_dir=args.sentence_audio_dir,
            force_refresh=args.force_refresh,
        )
        return (tag, path) if tag and path else None
    return _strict_sentence_audio(sentence, note, args, audio_pipeline)


def _strict_sentence_audio(
    sentence: str,
    note: LlmExampleNote,
    args: argparse.Namespace,
    audio_pipeline: ChineseAudioPipeline,
) -> tuple[str, Path]:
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


def _apply_replacement(client: AnkiConnectClient, note: LlmExampleNote, replacement: ReplacementExample) -> None:
    client.store_media_path(replacement.sentence_audio_path, replacement.sentence_audio_path.name)
    updates = {
        "ExampleFrag": replacement.example_html,
        "ExampleFlag": replacement.example_flag,
        "ExampleSource": replacement.example_source,
        "SentenceAudio": replacement.sentence_audio_field,
    }
    client.update_note_fields(note.note_id, updates)
    print(
        f"updated note={note.note_id} word={note.display_word} "
        f"source={replacement.example_source} flag={replacement.example_flag or '-'}"
    )


def _sync_or_raise(client: AnkiConnectClient, label: str) -> None:
    print(f"syncing {label}...", flush=True)
    client.sync_full()
    print(f"sync complete {label}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
