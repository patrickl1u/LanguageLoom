"""Read prepared voice samples without synthesizing or contacting a provider."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

from anki_builder_app.libs.tts.indextts import IndexTtsBackend

from .voices import IndexVoiceSettings, VoicePreset, voice_preset


PREVIEW_TEXT = "你好，這是一段中文語音示範。今天的天氣很好，我們一起練習聽力吧。"
PREVIEW_ASSETS = Path(__file__).parent / "samples"


class VoicePreviewUnavailable(ValueError):
    """A sample is absent or no longer matches the configured voice."""


@dataclass(frozen=True, slots=True)
class VoicePreviews:
    root: Path
    index_backend: IndexTtsBackend

    def read(self, preset: VoicePreset) -> bytes:
        """Return bounded, provenance-checked MP3 bytes; never generate audio."""

        if voice_preset(preset.preset_id, "zh") != preset:
            raise VoicePreviewUnavailable("Unsupported preview voice.")
        try:
            metadata = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
            sample = metadata["samples"][preset.preset_id]
            settings = json.loads(json.dumps(asdict(preset.settings)))
            if metadata["text"] != PREVIEW_TEXT or sample["settings"] != settings:
                raise ValueError("Preview settings changed")
            if isinstance(preset.settings, IndexVoiceSettings):
                if sample["index_identity"] != self.index_backend.cache_identity():
                    raise ValueError("Configured reference or model changed")
            with (self.root / f"{preset.preset_id}.mp3").open("rb") as stream:
                audio = stream.read(1_000_001)
            if not audio or len(audio) > 1_000_000:
                raise ValueError("Invalid sample size")
            if hashlib.sha256(audio).hexdigest() != sample["sha256"]:
                raise ValueError("Preview checksum mismatch")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise VoicePreviewUnavailable(
                "This voice preview is unavailable. You can still choose the voice."
            ) from exc
        return audio
