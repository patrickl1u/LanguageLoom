"""Diagnose how the app would build an Anki card candidate for one word."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv
import requests

from scripts import WORKSPACE_ROOT

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.factory import (
    create_configured_audio_registry,
    create_edge_tts_engine,
    create_index_tts_backend,
)
from anki_builder_app.libs.tts.edge_tts import EdgeTtsLibraryClient
from anki_builder_app.audio.service import AudioService
from anki_builder_app.configuration.runtime import (
    SenseFallbackProviderConfig,
    load_app_config,
)
from anki_builder_app.deck_content.models import AltFormPatch, GeneratedNoteCandidate
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.content.corpora.indexed_examples import (
    DefaultIndexedCorpusExampleProvider,
    configured_indexed_corpus_sources,
)
from anki_builder_app.content.corpora.example_retrieval import CorpusExampleSourceRegistry
from anki_builder_app.content.corpora.index import CorpusSearchSettings
from anki_builder_app.content.examples import TatoebaExampleProvider
from anki_builder_app.content.examples.factory import create_configured_tatoeba_source
from anki_builder_app.content.images import load_image_map
from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.kaikki import ChineseKaikkiSource, KaikkiSettings
from anki_builder_app.content.dictionaries.unihan import UnihanSettings, UnihanSource
from anki_builder_app.content.dictionaries.wiktionary import (
    WiktionarySettings,
    WiktionaryUsageNoteSource,
)
from anki_builder_app.content.llm.sense_fallback.cache import (
    SenseFallbackCacheRegistry,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    SenseFallbackConfig,
)
from anki_builder_app.content.llm.sense_fallback.service import (
    create_ollama_sense_fallback_service,
)
from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.deck_content.workflows.add_card_candidates import (
    build_candidates_for_term,
)
from anki_builder_app.deck_content.workflows.add_card_examples import (
    AddCardExampleSourceRegistry,
    IndexedCorpusAddCardExampleProvider,
    TatoebaAddCardExampleProvider,
)
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.observability.provider_stdout import (
    JsonStdoutProviderEventSink,
)


def main() -> int:
    """Print candidate diagnostics for one word and optional POS filter."""
    with requests.Session() as session:
        return _main(RequestsHttpClient(session))


def _main(http_client: ExternalHttpClient) -> int:
    """Run the diagnostic with an explicitly owned HTTP transport."""
    args = _parse_args()
    _load_env(args.env_file)
    app_config = load_app_config()
    image_map = load_image_map(args.image_map or app_config.bot.image_map_path)
    language_pack = ChineseLanguagePack(
        ChineseKaikkiSource(
            KaikkiSettings(
                verify_ssl=app_config.dictionary.kaikki_verify_ssl,
                timeout_seconds=app_config.dictionary.kaikki_timeout_seconds,
            ),
            http_client,
        ),
        CedictSource(app_config.dictionary.cedict_path),
        UnihanSource(
            UnihanSettings(
                zip_path=app_config.dictionary.unihan_zip_path,
                download_timeout_seconds=app_config.dictionary.unihan_download_timeout_seconds,
            ),
            http_client,
        ),
        WiktionaryUsageNoteSource(
            WiktionarySettings(
                cache_path=app_config.dictionary.wiktionary_cache_path,
                timeout_seconds=app_config.dictionary.wiktionary_timeout_seconds,
                user_agent=app_config.dictionary.wiktionary_user_agent,
            ),
            http_client,
        ),
    )
    card_template = ChineseVocabTemplate()
    profile_id = _diagnostic_profile_id()
    corpus_provider = DefaultIndexedCorpusExampleProvider(
        configured_indexed_corpus_sources(
            general_index_path=app_config.corpus.general_index_path,
            literary_index_path=app_config.corpus.literary_index_path,
            zhwiki_index_path=app_config.corpus.zhwiki_index_path,
            mnbvc_index_path=app_config.corpus.mnbvc_index_path,
            opus_local_index_path=app_config.corpus.opus_local_index_path,
            wmt_index_path=app_config.corpus.wmt_index_path,
        ),
        CorpusSearchSettings(
            candidate_limit=app_config.corpus.candidate_limit,
            query_timeout_seconds=app_config.corpus.query_timeout_seconds,
            parallelism=app_config.corpus.parallelism,
            debug=app_config.corpus.debug,
        ),
    )
    candidates = build_candidates_for_term(
        args.word,
        image_map=image_map,
        user_id=args.user_id,
        guild_id=args.guild_id,
        language_pack=language_pack,
        card_template=card_template,
        audio_facade=(
            AudioSynthesisFacade(
                service=AudioService(
                    create_configured_audio_registry(
                        app_config.tts,
                        create_edge_tts_engine(app_config.tts, EdgeTtsLibraryClient()),
                        create_index_tts_backend(app_config.tts, http_client),
                    )
                ),
                language_id="zh",
            )
            if args.with_tts
            else _DiagnosticAudioFacade()
        ),
        example_provider=AddCardExampleSourceRegistry(
            (
                IndexedCorpusAddCardExampleProvider(
                    corpus_provider,
                    CorpusExampleSourceRegistry(corpus_provider.source_policies()),
                ),
                TatoebaAddCardExampleProvider(
                    TatoebaExampleProvider(
                        source_adapter=create_configured_tatoeba_source(
                            app_config.tatoeba,
                            http_client,
                        ),
                        cache_scope=_diagnostic_cache_scope(
                            profile_id,
                            language_pack.pack_id,
                            card_template.template_id,
                        ),
                        language_code=language_pack.tatoeba_language_code(),
                    )
                ),
            )
        ),
        sense_fallback_provider=_diagnostic_sense_fallback_provider(
            config=app_config.sense_fallback,
            cache_path=app_config.paths.profile_sense_fallback_cache_path(
                profile_id,
                language_pack.pack_id,
                card_template.template_id,
            ),
            profile_id=profile_id,
            language_pack_id=language_pack.pack_id,
            card_template_id=card_template.template_id,
            http_client=http_client,
        ),
        media_dir=app_config.paths.media_dir,
    )
    selected = _filter_candidates(candidates, args.pos)
    print(_format_report(args.word, args.pos, candidates, selected))
    if args.json:
        print(json.dumps([_candidate_payload(candidate) for candidate in selected], ensure_ascii=False, indent=2))
    return 0 if selected else 1


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build and inspect card candidates using the app's existing lookup functions.",
    )
    parser.add_argument("--word", default="勞働", help="Word to diagnose. Defaults to 勞働.")
    parser.add_argument("--pos", default="Noun", help="Optional POS filter. Defaults to Noun.")
    parser.add_argument(
        "--env-file",
        default=str(WORKSPACE_ROOT / ".env.prod"),
        help="Environment file to load. Defaults to .env.prod.",
    )
    parser.add_argument("--image-map", help="Optional image map JSON path.")
    parser.add_argument("--user-id", type=int, default=0, help="Diagnostic user id for tag generation.")
    parser.add_argument("--guild-id", type=int, default=None, help="Diagnostic guild id for tag generation.")
    parser.add_argument("--with-tts", action="store_true", help="Generate real audio instead of stubbing TTS.")
    parser.add_argument("--json", action="store_true", help="Print full selected candidate fields as JSON.")
    return parser.parse_args()


def _load_env(env_file: str) -> None:
    path = Path(env_file)
    if path.exists():
        load_dotenv(path, override=True)
    load_dotenv(WORKSPACE_ROOT / ".env", override=False)


def _diagnostic_sense_fallback_provider(
    *,
    config: SenseFallbackProviderConfig,
    cache_path: Path,
    profile_id: str,
    language_pack_id: str,
    card_template_id: str,
    http_client: ExternalHttpClient,
):
    return create_ollama_sense_fallback_service(
        SenseFallbackConfig(
            enabled=config.enabled,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
            cache_path=cache_path,
            cache_version="v1",
            profile_id=profile_id,
            language_pack_id=language_pack_id,
            card_template_id=card_template_id,
            provider_id="ollama",
            temperature=config.temperature,
            top_p=config.top_p,
            top_k=config.top_k,
            seed=config.seed,
            num_ctx=config.num_ctx,
            num_predict=config.num_predict,
            thinking=config.thinking,
            definition_model=config.definition_model,
            example_generation_model=config.example_generation_model,
            example_judge_model=config.example_judge_model,
            definition_thinking=config.definition_thinking,
            example_generation_thinking=config.example_generation_thinking,
            example_judge_thinking=config.example_judge_thinking,
        ),
        JsonStdoutProviderEventSink(),
        cache_registry=SenseFallbackCacheRegistry(),
        client=ExternalHttpOllamaClient(config.base_url, http_client),
    )


def _diagnostic_profile_id() -> str:
    return os.getenv("STUDY_PROFILE_ID", "default-chinese").strip() or "default-chinese"


def _diagnostic_cache_scope(profile_id: str, language_pack_id: str, card_template_id: str) -> str:
    return "||".join(
        (
            f"profile:{profile_id}",
            f"language:{language_pack_id}",
            f"template:{card_template_id}",
        )
    )


class _DiagnosticAudioFacade:
    def synthesize_word(self, *args, **kwargs):
        return "[sound:diagnostic_word.mp3]", None

    def synthesize_sentence(self, *args, **kwargs):
        return "[sound:diagnostic_sentence.mp3]", None

    def strip_html_for_tts(self, text: str) -> str:
        return re.sub(r"<[^>]+>", "", html.unescape(text)).strip()


def _filter_candidates(candidates: list, pos: str) -> list:
    if not pos:
        return candidates
    wanted = pos.casefold()
    return [
        candidate
        for candidate in candidates
        if isinstance(candidate, GeneratedNoteCandidate)
        and _candidate_pos(candidate).casefold() == wanted
    ]


def _format_report(word: str, pos: str, candidates: list, selected: list) -> str:
    lines = [
        f"Word: {word}",
        f"POS filter: {pos or '(none)'}",
        f"Total candidates: {len(candidates)}",
        f"Selected candidates: {len(selected)}",
    ]
    if candidates:
        lines.append("")
        lines.append("All candidate types:")
        for candidate in candidates:
            lines.append(_candidate_summary(candidate))
    if selected:
        lines.append("")
        lines.append("Selected details:")
        for candidate in selected:
            lines.extend(_selected_details(candidate))
    return "\n".join(lines)


def _candidate_summary(candidate) -> str:
    if isinstance(candidate, AltFormPatch):
        return (
            f"- AltFormPatch term={candidate.term} "
            f"canonical_candidates={candidate.canonical_candidates}"
        )
    if isinstance(candidate, GeneratedNoteCandidate):
        fields = candidate.fields
        return (
            f"- GeneratedNoteCandidate label={candidate.summary_label} "
            f"secondary={fields.get('Simplified', '') or '-'} "
            f"pos={_candidate_pos(candidate) or '-'} "
            f"pronunciation={fields.get('Pinyin', '') or '-'} "
            f"note_key={candidate.note_key}"
        )
    return f"- {type(candidate).__name__}: {candidate!r}"


def _selected_details(candidate: GeneratedNoteCandidate) -> list[str]:
    fields = candidate.fields
    return [
        f"- note_key: {candidate.note_key}",
        f"  label/detail: {candidate.summary_label} / {candidate.summary_detail}",
        f"  primary/secondary: {fields.get('Traditional', '')} / {fields.get('Simplified', '')}",
        f"  pos/pronunciation: {_candidate_pos(candidate) or '-'} / {fields.get('Pinyin', '') or '-'}",
        f"  definition_source: {fields.get('DefinitionSource', '')}",
        f"  definition_flag: {fields.get('DefinitionFlag', '')}",
        f"  definition: {fields.get('Definition', '')}",
        f"  example_source: {fields.get('ExampleSource', '')}",
        f"  example_flag: {fields.get('ExampleFlag', '')}",
        f"  example: {fields.get('ExampleFrag', '')}",
        f"  alt_forms: {fields.get('AltForms', '')}",
        f"  source: {fields.get('Source', '')}",
        f"  tags: {', '.join(candidate.tags)}",
        f"  audio: {fields.get('Audio', '')}",
        f"  sentence_audio: {fields.get('SentenceAudio', '')}",
    ]


def _candidate_payload(candidate: GeneratedNoteCandidate) -> dict:
    return {
        "term": candidate.term,
        "display_label": candidate.summary_label,
        "detail_label": candidate.summary_detail,
        "note_key": candidate.note_key,
        "fields": candidate.fields,
        "tags": candidate.tags,
    }


def _candidate_pos(candidate: GeneratedNoteCandidate) -> str:
    return candidate.fields.get("POS", "") or candidate.summary_detail


if __name__ == "__main__":
    raise SystemExit(main())
