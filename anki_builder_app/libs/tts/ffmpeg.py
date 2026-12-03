"""Language-neutral audio conversion and cache helpers."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path


def audio_basename(text: str) -> str:
    """Return the deterministic MP3 cache filename for text."""
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    return f"tts_{digest}.mp3"


def sound_tag(filename: str) -> str:
    """Return an Anki sound field tag for a filename."""
    return f"[sound:{filename}]"


def transcode_to_mp3(
    src: Path,
    dst: Path,
    *,
    ffmpeg_path: str | None,
    pad_seconds: float = 0,
    log_prefix: str = "audio",
) -> bool:
    """Transcode audio to mono MP3, optionally appending silence."""
    if not ffmpeg_path or not Path(ffmpeg_path).exists():
        if src.suffix.lower() == ".mp3":
            print(f"  [{log_prefix}] ffmpeg not found; copying mp3 file", flush=True)
            shutil.copy2(src, dst)
            return dst.exists() and dst.stat().st_size > 0
        print(f"  [{log_prefix}] ffmpeg not found; cannot transcode wav to mp3", flush=True)
        return False

    cmd = [
        ffmpeg_path,
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ar",
        "44100",
        "-ac",
        "1",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "96k",
    ]
    if pad_seconds > 0:
        cmd += ["-af", f"apad=pad_dur={pad_seconds}"]
    cmd.append(str(dst))

    try:
        subprocess.run(
            cmd,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return dst.exists() and dst.stat().st_size > 0
    except Exception as exc:
        print(f"  [{log_prefix}] transcode failed: {exc}", flush=True)
        return False

