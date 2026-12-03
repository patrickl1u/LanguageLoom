"""Prepare immutable clips outside Anki, then commit one revision-bound note."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import time

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import EdgeVoiceSettings, voice_preset
from anki_builder_app.deck_content.workflows.editing.media import parse_sound_filename
from anki_builder_app.languages import LanguagePackRegistry
from anki_builder_app.libs.tts.indextts import IndexTtsBackend
from anki_builder_app.libs.tts.priority import TtsPriority

from .models import (
    AudioRefreshClaim, AudioRefreshCounts, AudioRefreshItem, AudioRefreshItemResult,
    audio_refresh_sync_state, AudioRefreshLeaseLostError, AudioRecording,
)
from .ports import AudioRefreshRepository
from .recognition import (
    EDGE_RECIPE, audio_field_sha256, index_recipe, recognize_audio,
    record_generated_audio, standard_audio_requests,
)
from .runtime import GatewayAudioRefreshRuntime


LOGGER = logging.getLogger(__name__)


class AudioRefreshOutputError(RuntimeError):
    """Synthesis did not yield a safe, nonempty audio artifact."""


@dataclass(frozen=True)
class AudioRefreshProcessor:
    runtime: GatewayAudioRefreshRuntime
    repository: AudioRefreshRepository
    languages: LanguagePackRegistry
    audio: AudioService
    index_backend: IndexTtsBackend
    runtime_root: Path
    media_directory: Callable[[str, str, str], Path]
    synthesis_timeout_seconds: float = 180

    def process(
        self, claim: AudioRefreshClaim, item: AudioRefreshItem,
        *, mutation_id: str, checkpoint: Callable[[], None],
    ) -> AudioRefreshItemResult:
        artifacts: list[Path] = []
        try:
            result = self._process(
                claim, item, mutation_id=mutation_id, checkpoint=checkpoint, artifacts=artifacts,
            )
        except Exception:
            self.retain(claim, artifacts)
            raise
        # A completed return proves the normal write/sync coordinator has
        # recorded its outcome. An expired owner must leave cleanup to recovery.
        try:
            self.repository.assert_claim(claim, allow_cancelled=True)
            for artifact in artifacts:
                artifact.unlink(missing_ok=True)
            if artifacts:
                directory = artifacts[0].parent
                if not any(directory.glob("zh_tts_*.mp3")):
                    for name in ("retained.json", "retained.tmp"):
                        report = directory / name
                        if not report.is_symlink():
                            report.unlink(missing_ok=True)
        except (OSError, AudioRefreshLeaseLostError):
            self.retain(claim, artifacts)
        return result

    def _process(
        self, claim: AudioRefreshClaim, item: AudioRefreshItem,
        *, mutation_id: str, checkpoint: Callable[[], None], artifacts: list[Path],
    ) -> AudioRefreshItemResult:
        job = self.repository.assert_claim(claim)
        note = self.runtime.read(job, item.note_id)
        checkpoint()
        pack = self.languages.get(job.snapshot.language_pack_id)
        requests = standard_audio_requests(
            pack, note.state.template_values(note.template),
            example_html=note.template.field_value(note.state.fields, note.template.example_field),
        )
        media_root = self.media_directory(
            job.snapshot.profile_id, job.snapshot.language_pack_id, job.snapshot.card_template_id,
        )
        roles = {AudioRole.WORD: note.template.word_audio_field,
                 AudioRole.SENTENCE: note.template.sentence_audio_field}
        recordings = self.repository.recordings_for_note(job.snapshot, item.note_id)
        manual_guards = self.repository.manual_guards_for_note(job.snapshot, item.note_id)
        try:
            index_identity = self.index_backend.cache_identity()
        except (OSError, ValueError):
            index_identity = None
        selected_voice = voice_preset(job.snapshot.voice_id, "zh")
        if isinstance(selected_voice.settings, EdgeVoiceSettings):
            recipe = EDGE_RECIPE
        elif index_identity is not None:
            recipe = index_recipe(index_identity)
        else:
            raise AudioRefreshOutputError("selected_voice_identity_unavailable")
        self.repository.bind_recipe(claim, recipe)
        facade = AudioSynthesisFacade(self.audio, "zh", preset=selected_voice)
        counts = AudioRefreshCounts()
        updates: dict[str, str] = {}
        prepared: dict[str, AudioRecording] = {}
        for role, field_name in roles.items():
            checkpoint()
            sound_field = note.state.fields.get(field_name or "", "")
            request = requests.get(role)
            if not field_name or not sound_field.strip() or request is None:
                counts = replace(counts, preserved=counts.preserved + 1)
                continue
            cache_root = media_root if role is AudioRole.WORD else media_root / "sentences"
            evidence = recognize_audio(
                request, sound_field, index_voice_identity=index_identity,
                recording=recordings.get(role.value), cache_dir=cache_root,
                manual_guards=manual_guards.get(role.value, ()),
            )
            if evidence.required_media_sha256 and not evidence.eligible:
                filename = parse_sound_filename(sound_field)
                observed = self.runtime.media_digest(job, filename) if filename else None
                # Failure to read required evidence is a preservation decision,
                # never permission to overwrite an unverified recording.
                if observed:
                    evidence = recognize_audio(
                        request, sound_field, index_voice_identity=index_identity,
                        recording=recordings.get(role.value), cache_dir=cache_root,
                        manual_guards=manual_guards.get(role.value, ()),
                        observed_media_sha256=observed,
                    )
            if not evidence.eligible:
                counts = replace(counts, preserved=counts.preserved + 1)
                continue
            if evidence.voice_id == job.snapshot.voice_id and evidence.recipe_id == recipe:
                counts = replace(counts, current=counts.current + 1)
                continue
            try:
                field, source = self.synthesize(facade, request, cache_root)
                checkpoint()
                immutable = self.stage(job.id, source, field)
            except (AudioRefreshOutputError, OSError, ValueError):
                counts = replace(counts, failed=counts.failed + 1)
                continue
            digest = hashlib.sha256(immutable.read_bytes()).hexdigest()
            sound_tag = f"[sound:{immutable.name}]"
            updates[field_name] = sound_tag
            artifacts.append(immutable)
            prepared[role.value] = record_generated_audio(
                request, sound_tag, voice_id=job.snapshot.voice_id, recipe_id=recipe,
                media_sha256=digest, mutation_id=mutation_id,
            )
        if not updates:
            return AudioRefreshItemResult(
                counts=counts, generation_state="failed" if counts.failed else "preserved",
                reason_code="synthesis_failed" if counts.failed else "no_eligible_audio",
            )
        counts = replace(counts, updated=len(updates))
        planned = AudioRefreshItemResult(
            counts=counts, generation_state="failed" if counts.failed else "completed",
            mutation_id=mutation_id, sync_state="unknown",
            reason_code="synthesis_failed" if counts.failed else "",
        )

        def before_write() -> None:
            checkpoint()
            # The ordinary note revision cannot see a manual audio edit that
            # keeps the same sound tag. Recheck its durable guard after Anki
            # admission, while foreground edits cannot race the first upload.
            current_guards = self.repository.manual_guards_for_note(job.snapshot, item.note_id)
            for role, field_name in roles.items():
                if field_name in updates and any(
                    guard.field_sha256 == audio_field_sha256(note.state.fields.get(field_name or "", ""))
                    for guard in current_guards.get(role.value, ())
                ):
                    raise AnkiConflictError("manual audio changed during refresh")
            self.repository.begin_mutation(
                claim, item, mutation_id, planned_result=planned, recordings=prepared,
            )

        mutation = self.runtime.commit(
            job, note, updates=updates, media=tuple(artifacts),
            mutation_id=mutation_id, before_write=before_write,
        )
        result = replace(planned, sync_state=audio_refresh_sync_state(mutation.sync.state.value),
                         sync_job_id=mutation.sync.sync_job_id)
        # The canonical outcome is already committed. Preserve provenance before
        # the progress acknowledgement so restart can recognize this exact media.
        self.repository.record_recordings(claim, item, prepared)
        return result

    def synthesize(
        self, facade: AudioSynthesisFacade, request: AudioRequest, output_dir: Path,
    ) -> tuple[str, Path]:
        deadline = time.monotonic() + self.synthesis_timeout_seconds
        if request.role is AudioRole.WORD:
            field, path = facade.synthesize_word(
                request.term, request.reading, output_dir,
                priority=TtsPriority.BACKGROUND, strict_voice=True,
                deadline_monotonic=deadline,
            )
        else:
            field, path = facade.synthesize_sentence(
                request.text, request.term, request.reading, str(output_dir),
                priority=TtsPriority.BACKGROUND, strict_voice=True,
                deadline_monotonic=deadline,
            )
        if path is None or not field or parse_sound_filename(field) != path.name:
            raise AudioRefreshOutputError("synthesis_output_unavailable")
        if path.is_symlink() or not path.resolve().is_relative_to(output_dir.resolve()):
            raise AudioRefreshOutputError("synthesis_output_outside_cache")
        if not path.is_file() or not 0 < path.stat().st_size <= 32 * 1024 * 1024:
            raise AudioRefreshOutputError("synthesis_output_invalid")
        return field, path

    def stage(self, job_id: str, source: Path, sound_field: str) -> Path:
        """Snapshot bytes under a content-addressed name owned by this job only."""
        if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id) is None:
            raise AudioRefreshOutputError("invalid_job_identity")
        root = self.runtime_root / "operations" / "audio-refresh"
        directory = root / job_id
        if root.is_symlink() or directory.is_symlink():
            raise AudioRefreshOutputError("staging_directory_invalid")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not directory.resolve().is_relative_to(self.runtime_root.resolve()):
            raise AudioRefreshOutputError("staging_directory_outside_runtime")
        data = source.read_bytes()
        if not data or len(data) > 32 * 1024 * 1024:
            raise AudioRefreshOutputError("staging_audio_invalid")
        digest = hashlib.sha256(data).hexdigest()
        request_identity = hashlib.sha256(sound_field.encode()).hexdigest()[:16]
        target = directory / f"zh_tts_{request_identity}_{digest[:32]}.mp3"
        if target.is_symlink():
            raise AudioRefreshOutputError("staging_file_invalid")
        try:
            with target.open("xb") as stream:
                stream.write(data)
        except FileExistsError:
            if target.read_bytes() != data:
                raise AudioRefreshOutputError("immutable_audio_collision") from None
        return target

    def retain(self, claim: AudioRefreshClaim, artifacts: list[Path]) -> None:
        """Keep uncertain uploads with a bounded, content-free owner report."""
        if not artifacts:
            return
        directory = artifacts[0].parent
        report = directory / "retained.json"
        if report.is_symlink():
            return
        try:
            payload = {
                "job_id": claim.job.id,
                "owner": "audio_refresh_recovery",
                "purpose": "uncertain_mutation_or_cleanup",
                "review_date": (datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat(),
                "artifacts": sorted(path.name for path in directory.glob("zh_tts_*.mp3")),
            }
            temporary = directory / "retained.tmp"
            # A stale owner may publish diagnostics, but never remove media.
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(payload, stream, sort_keys=True)
            temporary.replace(report)
        except OSError:
            LOGGER.warning("Audio refresh staging retention report unavailable job=%s", claim.job.id)
