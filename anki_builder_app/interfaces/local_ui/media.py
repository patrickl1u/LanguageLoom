"""Supported presentation media from the current Anki collection."""

from pathlib import Path

from anki.sound import SoundOrVideoTag
from anki.template import TemplateRenderOutput

MEDIA_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".avif": "image/avif",
    ".bmp": "image/bmp", ".svg": "image/svg+xml",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".opus": "audio/ogg", ".m4a": "audio/mp4",
    ".aac": "audio/aac", ".flac": "audio/flac", ".weba": "audio/webm",
}


def rendered_audio(output: TemplateRenderOutput, *, revealed: bool) -> dict[str, list[str | None]]:
    sides = {"q": output.question_av_tags}
    if revealed:
        sides["a"] = output.answer_av_tags
    return {
        side: [tag.filename if isinstance(tag, SoundOrVideoTag) else None for tag in tags]
        for side, tags in sides.items()
    }


def media_file(directory: Path, name: str) -> tuple[Path, str] | None:
    if (not name or name in {".", ".."} or any(char in name for char in "/\\:")
            or any(ord(char) < 32 for char in name)):
        return None
    path = directory / name
    media_type = MEDIA_TYPES.get(path.suffix.lower())
    if media_type and not directory.is_symlink() and not path.is_symlink() and path.is_file():
        return path, media_type
    return None
