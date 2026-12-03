"""Build the pinned, reproducible offline JmdictFurigana index (no runtime download)."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from anki_builder_app.languages.ja.analysis.furigana import normalize_kana, validated_segments

VERSION = "2.3.1+2026-09-25"
SOURCE_SHA256 = "2a8e206f0b171fa5acdce89e5f5798621b227175e5bfa2db6bd92fef63dd962e"
SOURCE_URL = "https://github.com/Doublevil/JmdictFurigana/releases/download/2.3.1%2B2026-09-25/JmdictFurigana.json"


def build_index(source: Path, output: Path, *, expected_sha256: str = SOURCE_SHA256) -> dict[str, object]:
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("JmdictFurigana source checksum mismatch")
    rows: dict[tuple[str, str], str | None] = {}
    for entry in json.loads(raw.decode("utf-8-sig")):
        text, reading = entry["text"], normalize_kana(entry["reading"])
        parts = validated_segments(text, reading, entry["furigana"])
        key = (text, reading)
        serialized = json.dumps(
            [{"ruby": part.text, **({"rt": part.kana} if part.kana else {})} for part in parts],
            ensure_ascii=False, separators=(",", ":"),
        ) if parts else None
        if key in rows and rows[key] != serialized:
            rows[key] = None  # Conflicting alignment is deliberately unavailable.
        else:
            rows[key] = serialized
    if output.exists():
        raise FileExistsError(output)
    with closing(sqlite3.connect(output)) as connection:
        connection.execute("PRAGMA page_size = 4096")
        connection.execute("CREATE TABLE alignment(text TEXT, reading TEXT, segments TEXT NOT NULL, PRIMARY KEY(text, reading)) WITHOUT ROWID")
        connection.executemany("INSERT INTO alignment VALUES (?, ?, ?)",
                               ((text, reading, parts) for (text, reading), parts in sorted(rows.items()) if parts))
        connection.commit()
        connection.execute("VACUUM")
    return {"version": VERSION, "source_url": SOURCE_URL, "source_sha256": expected_sha256,
            "index_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            "entries": sum(value is not None for value in rows.values()),
            "excluded": sum(value is None for value in rows.values())}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    args = parser.parse_args()
    manifest = build_index(args.source, args.output)
    args.manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
