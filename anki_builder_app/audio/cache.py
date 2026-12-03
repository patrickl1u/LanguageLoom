"""Audio cache key helper."""

from __future__ import annotations

import hashlib

from .models import AudioRequest


class AudioCache:
    """Build stable media filenames for language-aware audio requests."""

    def filename(
        self,
        request: AudioRequest,
        *,
        engine_id: str,
        adapter_version: str,
        backend: str,
        pad_seconds: float = 0,
    ) -> str:
        """Return a stable MP3 filename for a concrete audio synthesis request."""

        parts = [
            request.language_id,
            request.role.value,
            engine_id,
            backend,
            request.voice,
            request.text,
            request.term,
            request.reading,
            adapter_version,
            f"pad={pad_seconds:g}",
        ]
        raw = "\x1f".join(parts)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        return f"{request.language_id}_tts_{digest}.mp3"
