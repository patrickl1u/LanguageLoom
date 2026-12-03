"""Constrained media helpers shared by edit capabilities."""

from __future__ import annotations

import html
from pathlib import Path
import re
import logging
import shutil
import tempfile

from .models import EditMediaUnavailableError


def require_edit_media(paths: list[Path]) -> None:
    """Check every required input before sync or the first Anki mutation."""
    for path in paths:
        try:
            if not path.is_file():
                raise EditMediaUnavailableError()
            with path.open("rb") as stream:
                if not stream.read(1):
                    raise EditMediaUnavailableError()
        except OSError as exc:
            raise EditMediaUnavailableError() from exc


def own_preview_audio(path: Path, sound_field: str, media_dir: Path) -> Path:
    """Snapshot cached audio without changing its Anki filename or cache key."""
    root = normalized_media_path(media_dir)
    source = normalized_media_path(path)
    if not source.is_relative_to(root) or parse_sound_filename(sound_field) != source.name:
        raise EditMediaUnavailableError()
    require_edit_media([source])
    preview_root = root / ".audio-previews"
    if preview_root.is_symlink():
        raise EditMediaUnavailableError()
    preview_root.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=preview_root))
    owned = directory / source.name
    try:
        shutil.copyfile(source, owned)
        require_edit_media([owned])
    except (OSError, EditMediaUnavailableError) as exc:
        discard_preview_audio(owned, media_dir)
        raise EditMediaUnavailableError() from exc
    return owned


def discard_preview_audio(
    path: Path, media_dir: Path, *, protected_paths: tuple[Path, ...] = (),
) -> None:
    """Remove only a single owned snapshot and its now-empty directory."""
    candidate = normalized_media_path(path)
    root = normalized_media_path(media_dir) / ".audio-previews"
    if candidate.parent.parent != root or candidate in {
        normalized_media_path(protected) for protected in protected_paths
    }:
        return
    try:
        candidate.unlink(missing_ok=True)
        candidate.parent.rmdir()
    except FileNotFoundError:
        pass
    except OSError:
        logging.getLogger(__name__).warning("Preview audio cleanup incomplete")


def image_field_html(filename: str) -> str:
    """Return an escaped Anki image field for one stored media filename."""

    return f'<img src="{html.escape(filename)}">'


def parse_sound_filename(sound_field: str) -> str | None:
    """Return the filename from one complete Anki sound field."""

    match = re.fullmatch(r"\[sound:([^\[\]]+)]", sound_field.strip())
    return match.group(1) if match else None


def delete_audio_file(
    sound_field: str,
    directories: list[Path],
    *,
    protected_paths: list[Path] | None = None,
) -> None:
    """Delete a referenced audio file from approved media directories."""

    filename = parse_sound_filename(sound_field)
    if not filename:
        return
    protected = {
        normalized_media_path(path)
        for path in protected_paths or ()
    }
    for directory in directories:
        root = normalized_media_path(directory)
        candidate = normalized_media_path(directory / filename)
        if not candidate.is_relative_to(root):
            continue
        if candidate in protected:
            print(f"  [edit] kept cached audio still in use: {candidate}")
            continue
        if not candidate.exists():
            continue
        try:
            candidate.unlink()
            print(f"  [edit] deleted cached audio: {candidate}")
        except OSError as exc:
            print(f"  [edit] delete failed {candidate}: {exc}")


def normalized_media_path(path: Path) -> Path:
    """Resolve a media path without requiring the file to exist."""

    return path.resolve(strict=False)
