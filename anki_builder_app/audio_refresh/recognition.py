"""Conservative recognition of generated audio without synthesis or model loads.

Legacy filenames establish compatibility with a normal generation request, not
authorship. Persisted provenance or an existing trusted cache adds byte identity.
Unknown inputs and explicit manual/imported recordings are always preserved.
"""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import (
    EDGE_CACHE_VERSION,
    ENGINE_ID,
    INDEXTTS_CACHE_VERSION,
    WORD_AUDIO_PAD_SECONDS,
)
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.audio.voices import (
    CHINESE_INDEX_VOICE,
    CHINESE_VOICES,
    EdgeVoiceSettings,
)
from anki_builder_app.deck_content.templates import ParsedTemplateFields
from anki_builder_app.deck_content.workflows.editing.media import parse_sound_filename
from anki_builder_app.languages import LanguagePack

from .models import AudioRecording

MAX_CACHE_BYTES = 100 * 1024 * 1024
EDGE_RECIPE = f"chinese-edge-{EDGE_CACHE_VERSION}"
INDEX_RECIPE = f"chinese-indextts-{INDEXTTS_CACHE_VERSION}"
LEGACY_INDEX_RECIPE = "chinese-indextts-2"


def index_recipe(identity: str) -> str:
    """Bind the current Index recipe to exact model, source and reference bytes."""
    if re.fullmatch(r"indextts-provenance-v1-[0-9a-f]{64}", identity) is None:
        raise ValueError("IndexTTS cache provenance is unavailable")
    return f"{INDEX_RECIPE}:{identity}"


def audio_field_sha256(sound_field: str) -> str:
    return hashlib.sha256(sound_field.encode("utf-8")).hexdigest()


def audio_media_sha256(path: Path) -> str:
    """Hash one bounded regular audio asset without following its final symlink."""
    digest = _cache_digest(path)
    if digest is None:
        raise ValueError("audio asset is unavailable")
    return digest


def audio_request_sha256(request: AudioRequest) -> str:
    """Bind inputs independently from the chosen replacement voice or scheduling."""
    payload = [
        request.language_id,
        request.role.value,
        request.text,
        request.term,
        request.reading,
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class AudioRecognition:
    eligible: bool
    reason: str
    recipe_id: str = ""
    voice_id: str = ""
    required_media_sha256: str = ""


def standard_audio_requests(
    language_pack: LanguagePack,
    values: ParsedTemplateFields,
    *,
    example_html: str,
) -> dict[AudioRole, AudioRequest]:
    """Reuse normal generation preparation; never infer manual spoken inputs."""
    if language_pack.pack_id != "chinese":
        return {}
    word = language_pack.generated_word_audio_input(
        primary=values.primary,
        term=values.secondary,
        pronunciation=values.pronunciation,
    )
    sentence = language_pack.generated_sentence_audio_input(
        example_html=example_html,
        primary=values.primary,
        term=values.secondary,
        pronunciation=values.pronunciation,
    )
    requests = {}
    if word.term_text.strip():
        requests[AudioRole.WORD] = AudioRequest(
            language_id="zh",
            role=AudioRole.WORD,
            term=word.term_text,
            reading=word.pronunciation_hint,
        )
    if sentence.sentence_text.strip():
        requests[AudioRole.SENTENCE] = AudioRequest(
            language_id="zh",
            role=AudioRole.SENTENCE,
            text=sentence.sentence_text,
            term=sentence.term_text,
            reading=sentence.pronunciation_hint,
        )
    return requests


def record_generated_audio(
    request: AudioRequest,
    sound_field: str,
    *,
    voice_id: str,
    recipe_id: str,
    media_sha256: str,
    mutation_id: str,
) -> AudioRecording:
    """Build provenance for persistence only after a confirmed guarded write."""
    if parse_sound_filename(sound_field) is None:
        raise ValueError("generated audio requires one sound tag")
    return AudioRecording(
        "generated",
        recipe_id,
        voice_id,
        audio_field_sha256(sound_field),
        media_sha256,
        audio_request_sha256(request),
        mutation_id,
    )


def recognize_audio(
    request: AudioRequest,
    sound_field: str,
    *,
    index_voice_identity: str | None = None,
    recording: AudioRecording | None = None,
    manual_guards: Sequence[AudioRecording] = (),
    observed_media_sha256: str | None = None,
    cache_dir: Path | None = None,
) -> AudioRecognition:
    """Recognize exact fixed recipes, requiring known bytes when available."""
    if any(guard.origin == "manual" and guard.field_sha256 == audio_field_sha256(sound_field)
           for guard in manual_guards):
        return AudioRecognition(False, "manual_or_imported")
    if recording is not None and recording.origin != "generated":
        return AudioRecognition(False, "manual_or_imported")
    if request.language_id != "zh" or request.role not in {
        AudioRole.WORD,
        AudioRole.SENTENCE,
    }:
        return AudioRecognition(False, "unsupported_audio")
    filename = parse_sound_filename(sound_field)
    if filename is None or Path(filename).name != filename or "\\" in filename:
        return AudioRecognition(False, "unknown_sound_field")
    if (
        observed_media_sha256 is not None
        and re.fullmatch(r"[0-9a-f]{64}", observed_media_sha256) is None
    ):
        return AudioRecognition(False, "invalid_media_digest")
    if recording is not None:
        base_recipe, separator, identity = recording.recipe_id.partition(":")
        if (
            base_recipe not in {EDGE_RECIPE, INDEX_RECIPE, LEGACY_INDEX_RECIPE}
            or recording.voice_id not in {voice.preset_id for voice in CHINESE_VOICES}
            or (separator and (base_recipe == EDGE_RECIPE or re.fullmatch(
                r"indextts-provenance-v1-[0-9a-f]{64}", identity,
            ) is None))
        ):
            return AudioRecognition(False, "unknown_recorded_recipe")
        is_index = recording.voice_id == CHINESE_INDEX_VOICE.preset_id
        if is_index == (base_recipe == EDGE_RECIPE):
            return AudioRecognition(False, "unknown_recorded_recipe")
        if recording.field_sha256 != audio_field_sha256(
            sound_field
        ) or recording.request_sha256 != audio_request_sha256(request):
            return AudioRecognition(False, "stale_recording")
        return _verify_bytes(
            recording.recipe_id,
            recording.voice_id,
            recording.media_sha256,
            observed_media_sha256,
            "recorded_generated",
        )

    # These shapes can be identical to an explicit spoken-text override.
    if (request.role == AudioRole.WORD and not request.reading.strip()) or (
        request.role == AudioRole.SENTENCE
        and not request.term.strip()
        and not request.reading.strip()
    ):
        return AudioRecognition(False, "ambiguous_legacy_input")
    recipes = _legacy_filenames(request, index_voice_identity)
    match = recipes.get(filename)
    if match is None:
        return AudioRecognition(False, "unknown_legacy_audio")
    recipe_id, voice_id = match
    if cache_dir is not None:
        try:
            cache_digest = _cache_digest(cache_dir / filename)
        except (OSError, ValueError):
            return AudioRecognition(False, "unavailable_cache_evidence")
        if cache_digest is not None:
            return _verify_bytes(
                recipe_id,
                voice_id,
                cache_digest,
                observed_media_sha256,
                "verified_legacy_cache",
            )
    return AudioRecognition(True, "recognized_legacy_recipe", recipe_id, voice_id)


def _verify_bytes(
    recipe_id: str,
    voice_id: str,
    expected: str,
    observed: str | None,
    reason: str,
) -> AudioRecognition:
    if observed is None:
        return AudioRecognition(
            False, "media_verification_required", recipe_id, voice_id, expected
        )
    if observed != expected:
        return AudioRecognition(False, "media_changed", recipe_id, voice_id, expected)
    return AudioRecognition(True, reason, recipe_id, voice_id, expected)


def _legacy_filenames(
    request: AudioRequest, index_voice_identity: str | None
) -> dict[str, tuple[str, str]]:
    cache = AudioCache()
    padding = WORD_AUDIO_PAD_SECONDS if request.role == AudioRole.WORD else 0
    recipes: dict[str, tuple[str, str]] = {}
    for preset in CHINESE_VOICES:
        if isinstance(preset.settings, EdgeVoiceSettings):
            filename = cache.filename(
                AudioRequest(
                    language_id="zh",
                    role=request.role,
                    text=request.text,
                    term=request.term,
                    reading=request.reading,
                    voice=preset.settings.voice,
                ),
                engine_id=ENGINE_ID,
                adapter_version=EDGE_CACHE_VERSION,
                backend="edge",
                pad_seconds=padding,
            )
            recipes[filename] = (EDGE_RECIPE, preset.preset_id)
    if index_voice_identity is not None and re.fullmatch(
        r"indextts-provenance-v1-[0-9a-f]{64}", index_voice_identity
    ):
        # Version 2 predates emotion-bound cache keys, with the same public
        # provenance format. Unknown references/older formats remain unrecognized.
        for version, recipe in (
            (INDEXTTS_CACHE_VERSION, INDEX_RECIPE),
            ("2", LEGACY_INDEX_RECIPE),
        ):
            filename = cache.filename(
                AudioRequest(
                    language_id="zh",
                    role=request.role,
                    text=request.text,
                    term=request.term,
                    reading=request.reading,
                    voice=index_voice_identity,
                ),
                engine_id=ENGINE_ID,
                adapter_version=version,
                backend="indextts",
                pad_seconds=padding,
            )
            recipes[filename] = (f"{recipe}:{index_voice_identity}", CHINESE_INDEX_VOICE.preset_id)
    return recipes


def _cache_digest(path: Path) -> str | None:
    """Read one existing cache asset without following its final symlink."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_CACHE_BYTES:
            raise ValueError("invalid cached audio evidence")
        digest = hashlib.sha256()
        count = 0
        while chunk := stream.read(1024 * 1024):
            count += len(chunk)
            if count > MAX_CACHE_BYTES:
                raise ValueError("cached audio evidence is oversized")
            digest.update(chunk)
        after = os.fstat(stream.fileno())
        if count != info.st_size or (after.st_size, after.st_mtime_ns) != (
            info.st_size,
            info.st_mtime_ns,
        ):
            raise ValueError("cached audio evidence changed during observation")
        return digest.hexdigest()
