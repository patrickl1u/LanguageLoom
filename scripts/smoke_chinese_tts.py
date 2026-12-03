"""Run one uncached, container-local staging IndexTTS synthesis smoke."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import tempfile

from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE
from anki_builder_app.composition import create_app_container
from anki_builder_app.configuration.runtime import (
    AppConfig,
    TtsConfig,
    load_app_config,
)
from anki_builder_app.libs.tts.indextts import IndexTtsBackend


SMOKE_TEXT = "\u4eca\u5929\u7684\u5929\u6c23\u5f88\u597d\u3002"


def main() -> int:
    """Run the staging-only smoke and return a process exit code."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temp-root", type=Path, default=Path("/tmp"))
    args = parser.parse_args()
    try:
        config = _staging_smoke_config(load_app_config())
        container = create_app_container(config)
        try:
            audio_service = container.get(AudioService)
            backend = container.get(IndexTtsBackend)
            byte_count = run_smoke(
                audio_service=audio_service,
                backend=backend,
                tts_config=config.tts,
                temp_root=args.temp_root,
            )
        finally:
            container.close()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"IndexTTS staging smoke failed: {exc}", file=sys.stderr, flush=True)
        return 1
    print(
        f"IndexTTS staging smoke passed with {byte_count} verified MP3 bytes.",
        flush=True,
    )
    return 0


def _staging_smoke_config(config: AppConfig) -> AppConfig:
    if config.environment.name != "staging":
        raise RuntimeError(
            "the container-local IndexTTS smoke is restricted to staging"
        )
    return replace(
        config,
        tts=replace(
            config.tts,
            edge_fallback_enabled=False,
            chinese_sentence_edge_fallback_enabled=False,
        ),
    )


def run_smoke(
    *,
    audio_service: AudioService,
    backend: IndexTtsBackend,
    tts_config: TtsConfig,
    temp_root: Path,
) -> int:
    """Synthesize and validate one uncached Chinese MP3 through live providers."""

    if not temp_root.is_dir():
        raise RuntimeError(f"temporary root is not a directory: {temp_root}")
    if backend.load_model(edge_fallback_enabled=False) is None:
        raise RuntimeError("Configured IndexTTS backend was not ready before synthesis")

    smoke_dir_path: Path | None = None
    byte_count = 0
    try:
        with tempfile.TemporaryDirectory(
            prefix="anki-builder-indextts-smoke-",
            dir=temp_root,
        ) as smoke_dir:
            smoke_dir_path = Path(smoke_dir)
            result = audio_service.synthesize(
                AudioRequest(
                    language_id="zh",
                    role=AudioRole.SENTENCE,
                    preset=CHINESE_INDEX_VOICE,
                    text=SMOKE_TEXT,
                    output_dir=smoke_dir_path,
                    force_refresh=True,
                )
            )
            if result.path is None:
                raise RuntimeError("configured Chinese provider returned no audio")
            output_path = result.path.resolve()
            if not output_path.is_relative_to(smoke_dir_path.resolve()):
                raise RuntimeError("Chinese provider published outside the smoke directory")
            if output_path.suffix.casefold() != ".mp3" or not output_path.is_file():
                raise RuntimeError("Chinese provider did not publish an MP3 file")
            byte_count = output_path.stat().st_size
            if byte_count <= 0:
                raise RuntimeError("Chinese provider published an empty MP3 file")
            expected_sound_field = f"[sound:{output_path.name}]"
            if result.sound_field != expected_sound_field:
                raise RuntimeError("Chinese provider returned a mismatched sound field")
            _validate_mp3(output_path, tts_config.ffmpeg_path)
            if backend.load_model(edge_fallback_enabled=False) is None:
                raise RuntimeError("Configured IndexTTS backend was not ready after synthesis")
    finally:
        if smoke_dir_path is not None and smoke_dir_path.exists():
            raise RuntimeError(f"smoke temporary directory was not removed: {smoke_dir_path}")
    return byte_count


def _validate_mp3(path: Path, ffmpeg_path: str | None) -> None:
    if not ffmpeg_path:
        raise RuntimeError("FFMPEG_PATH is required to validate staging smoke audio")
    executable = Path(ffmpeg_path)
    if not executable.is_file():
        raise RuntimeError(f"configured ffmpeg executable is missing: {executable}")
    subprocess.run(
        [
            str(executable),
            "-v",
            "error",
            "-i",
            str(path),
            "-f",
            "null",
            "-",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=30,
    )


if __name__ == "__main__":
    raise SystemExit(main())
