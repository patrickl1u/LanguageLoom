"""Prepare the Language Lab recording catalog from the licensed Shtooka archive."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory

ARCHIVE_SHA256 = {
    "wuu-tatoeba-congcong": "10ce62d0027592c11c1cba082ccf12fde643619bc778287a5f1c468507e0b8f2",
    "wuu-balm-congcong": "e3f1fae7d767dd7fe57f878a0e21b20b724e9369ca8604778129d5174bfbe21b",
    "wuu-balm-congcong-num": "64e18bf1cbe3e2dc194c161b8bbb2165fd1959f95315fd0fca6cec305dcf5b2a",
}
CURRICULUM = (Path(__file__).resolve().parents[1]
              / "anki_builder_app/interfaces/local_ui/curriculum_data/shanghainese.json")


def prepare(archive_paths: dict[str, Path], destination: Path) -> None:
    lessons = json.loads(CURRICULUM.read_text(encoding="utf-8"))
    clips: dict[str, dict[str, str]] = {key: {} for key in ARCHIVE_SHA256}
    for lesson in lessons.values():
        for row in lesson:
            clips["wuu-tatoeba-congcong"][row["clip"]] = row["example"]
            clips[row["word_source"]][row["word_clip"]] = row["form"]
    for key, codes in clips.items():
        if any(not re.fullmatch(r"wuu-[0-9a-f]{8}", code) for code in codes):
            raise ValueError("Invalid lesson recording ID.")
        with archive_paths[key].open("rb") as source:
            if file_digest(source, "sha256").hexdigest() != ARCHIVE_SHA256[key]:
                raise ValueError(f"The {key} archive checksum does not match the reviewed source.")
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError("Use a new recording catalog directory.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix="wuu-build-") as temporary:
        catalog = Path(temporary) / "catalog"
        catalog.mkdir()
        manifest = []
        for key, recordings in clips.items():
            wanted = {f"flac/{code}.flac": code for code in recordings}
            with tarfile.open(archive_paths[key], mode="r|xz") as archive:
                for member in archive:
                    code = wanted.get(member.name)
                    if code is None:
                        continue
                    source = archive.extractfile(member) if member.isfile() else None
                    if source is None:
                        raise ValueError(f"Missing audio for {code}.")
                    filename = f"{code}.mp3"
                    output = catalog / filename
                    subprocess.run(
                        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-f", "flac", "-i", "pipe:0",
                         "-ar", "24000", "-ac", "1", "-codec:a", "libmp3lame", "-b:a", "96k", str(output)],
                        input=source.read(), check=True, timeout=30,
                    )
                    manifest.append({"text": recordings[code], "file": filename, "sha256": sha256(output.read_bytes()).hexdigest()})
                    wanted.pop(member.name)
            if wanted:
                raise ValueError(f"Missing {len(wanted)} recordings in the source archive.")
        (catalog / "manifest.json").write_text(
            json.dumps({"version": 1, "clips": manifest}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        catalog.rename(destination)
    print(f"Prepared {len(manifest)} Shanghainese recordings.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--words", type=Path, required=True)
    parser.add_argument("--numbers", type=Path, required=True)
    args = parser.parse_args()
    prepare({"wuu-tatoeba-congcong": args.archive, "wuu-balm-congcong": args.words,
             "wuu-balm-congcong-num": args.numbers}, args.destination)
