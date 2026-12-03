from __future__ import annotations

import argparse
import ast
import csv
import re
import shutil
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path

from .registry import CORPORA, OpusMosesCorpusSpec
from .store import CorpusStore, InstalledCorpus


def download_corpus(
    key: str,
    store: CorpusStore,
    *,
    force: bool = False,
    local_path: str | None = None,
) -> InstalledCorpus:
    spec = CORPORA[key]
    store.ensure_dirs()
    installed = store.load_manifest()
    if key in installed and not force:
        return installed[key]

    extract_dir = store.extracted_dir / key
    if force and extract_dir.exists():
        shutil.rmtree(extract_dir)

    if spec.kind in {"bwb_local", "guofeng_local"}:
        if not local_path:
            raise ValueError(
                f"{key} is not directly downloadable from the public repo archive. "
                "Pass --local-path pointing to the locally downloaded corpus folder."
            )
        zh_path, en_path = process_bwb_local(
            Path(local_path),
            store.root / "processed" / key,
            output_name=key,
        )
    else:
        archive_path = store.raw_dir / f"{key}.zip"
        if force or not archive_path.exists():
            download_file(spec.url, archive_path)

        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive_path, "r") as archive:
            archive.extractall(extract_dir)

        if spec.kind == "mac_tsv_zip":
            zh_path, en_path = process_mac_tsvs(extract_dir, store.root / "processed" / key)
        else:
            zh_path, en_path = find_opus_pair(extract_dir, spec)

    record = InstalledCorpus(
        key=key,
        name=spec.display_name,
        zh_path=str(zh_path),
        en_path=str(en_path),
        priority=spec.priority,
        url=spec.url,
    )
    store.record_install(record)
    return record


def download_file(url: str, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url) as response, destination.open("wb") as handle:
        shutil.copyfileobj(response, handle)


def find_opus_pair(extract_dir: Path, spec: OpusMosesCorpusSpec) -> tuple[Path, Path]:
    files = [path for path in extract_dir.rglob("*") if path.is_file()]
    zh_matches = [
        path for path in files
        if path.name.endswith(f".{spec.zh_suffix}") or path.suffix == f".{spec.zh_suffix}"
    ]
    en_matches = [
        path for path in files
        if path.name.endswith(f".{spec.en_suffix}") or path.suffix == f".{spec.en_suffix}"
    ]
    if not zh_matches or not en_matches:
        names = ", ".join(path.name for path in files[:20])
        raise FileNotFoundError(
            f"Could not find aligned {spec.en_suffix}/{spec.zh_suffix} files in "
            f"{extract_dir}. Saw: {names}"
        )
    return zh_matches[0], en_matches[0]


def process_mac_tsvs(extract_dir: Path, output_dir: Path) -> tuple[Path, Path]:
    tsv_files = sorted(
        path
        for path in extract_dir.rglob("*.tsv")
        if "\\tsv\\" in str(path) or "/tsv/" in str(path)
    )
    if not tsv_files:
        raise FileNotFoundError(f"Could not find MAC TSV files under {extract_dir}.")

    output_dir.mkdir(parents=True, exist_ok=True)
    zh_path = output_dir / "mac.zh"
    en_path = output_dir / "mac.en"

    seen: set[tuple[str, str]] = set()
    with (
        zh_path.open("w", encoding="utf-8", newline="") as zh_handle,
        en_path.open("w", encoding="utf-8", newline="") as en_handle,
    ):
        for tsv_path in tsv_files:
            text = decode_utf8_with_cp1252_fallback(tsv_path.read_bytes())
            reader = csv.reader(text.splitlines(), delimiter="\t")
            for row in reader:
                if len(row) < 2:
                    continue
                zh = " ".join(row[0].split())
                en = " ".join(row[1].split())
                if not zh or not en:
                    continue
                key = (zh, en)
                if key in seen:
                    continue
                seen.add(key)
                zh_handle.write(zh + "\n")
                en_handle.write(en + "\n")

    return zh_path, en_path


def process_bwb_local(
    input_path: Path,
    output_dir: Path,
    output_name: str = "bwb",
    dedupe: bool = False,
) -> tuple[Path, Path]:
    if not input_path.exists():
        raise FileNotFoundError(f"BWB local path does not exist: {input_path}")

    output_dir.mkdir(parents=True, exist_ok=True)
    zh_path = output_dir / f"{output_name}.zh"
    en_path = output_dir / f"{output_name}.en"

    pairs = list(iter_bwb_file_pairs(input_path))
    if not pairs:
        raise FileNotFoundError(
            "Could not find local literary corpus pairs. Expected BWB files such as "
            "Book*/N.chs_re.an.txt + Book*/N.ref_re.an.txt, unannotated "
            "Book*/N.chs_re.txt + Book*/N.ref_re.txt, CSV files such as "
            "test.chs.csv + test.ref.csv, or GuoFeng-style train.zh + train.en."
        )

    seen: set[tuple[str, str]] = set()
    with (
        zh_path.open("w", encoding="utf-8", newline="") as zh_handle,
        en_path.open("w", encoding="utf-8", newline="") as en_handle,
    ):
        for source_path, target_path in pairs:
            for zh, en in iter_parallel_lines(source_path, target_path):
                zh = clean_bwb_annotation(zh)
                en = clean_bwb_annotation(en)
                if not zh or not en:
                    continue
                key = (zh, en)
                if dedupe:
                    if key in seen:
                        continue
                    seen.add(key)
                zh_handle.write(zh + "\n")
                en_handle.write(en + "\n")

    return zh_path, en_path


def iter_bwb_file_pairs(input_path: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    csv_zh = input_path / "test.chs.csv"
    csv_en = input_path / "test.ref.csv"
    if csv_zh.exists() and csv_en.exists():
        pairs.append((csv_zh, csv_en))

    for zh_path in sorted_valid_paths(input_path, "*.chs_re.an.txt"):
        en_path = zh_path.with_name(zh_path.name.replace(".chs_re.an.txt", ".ref_re.an.txt"))
        if en_path.exists():
            pairs.append((zh_path, en_path))
    for zh_path in sorted_valid_paths(input_path, "*.chs_re.txt"):
        en_path = zh_path.with_name(zh_path.name.replace(".chs_re.txt", ".ref_re.txt"))
        if en_path.exists():
            pairs.append((zh_path, en_path))
    for zh_path in sorted_valid_paths(input_path, "*.zh"):
        en_path = zh_path.with_suffix(".en")
        if en_path.exists():
            pairs.append((zh_path, en_path))
    for zh_path in sorted_valid_paths(input_path, "*.chs"):
        en_path = zh_path.with_suffix(".enu")
        if en_path.exists():
            pairs.append((zh_path, en_path))
    for zh_path in sorted_valid_paths(input_path, "*-CH.txt"):
        en_path = zh_path.with_name(zh_path.name.replace("-CH.txt", "-EN.txt"))
        if en_path.exists():
            pairs.append((zh_path, en_path))
    return pairs


def sorted_valid_paths(input_path: Path, pattern: str) -> list[Path]:
    return sorted(
        path
        for path in input_path.rglob(pattern)
        if "__MACOSX" not in path.parts and not path.name.startswith("._")
    )


def iter_parallel_lines(zh_path: Path, en_path: Path) -> Iterator[tuple[str, str]]:
    with (
        zh_path.open("r", encoding="utf-8-sig", newline="") as zh_handle,
        en_path.open("r", encoding="utf-8-sig", newline="") as en_handle,
    ):
        if zh_path.suffix.lower() == ".csv" or en_path.suffix.lower() == ".csv":
            zh_reader = csv.reader(zh_handle, delimiter="\t")
            en_reader = csv.reader(en_handle, delimiter="\t")
            for zh_row, en_row in zip(
                zh_reader,
                en_reader,
                strict=False,
            ):
                if not zh_row or not en_row:
                    continue
                yield csv_text_cell(zh_row), csv_text_cell(en_row)
        else:
            for zh_line, en_line in zip(
                zh_handle,
                en_handle,
                strict=False,
            ):
                zh_parts = split_parallel_segment_line(zh_line)
                en_parts = split_parallel_segment_line(en_line)
                if len(zh_parts) > 1 and len(zh_parts) == len(en_parts):
                    yield from zip(zh_parts, en_parts, strict=True)
                else:
                    yield zh_line, en_line


def csv_text_cell(row: list[str]) -> str:
    if len(row) >= 4:
        try:
            tokens = ast.literal_eval(row[3])
        except (SyntaxError, ValueError):
            return row[3]
        if isinstance(tokens, list):
            if row[2] == "zh":
                return "".join(str(token) for token in tokens)
            return " ".join(str(token) for token in tokens)
    return row[0] if len(row) == 1 else row[-1]


def split_parallel_segment_line(line: str) -> list[str]:
    return [part.strip() for part in line.split("<sep>") if part.strip()]


_BWB_TAG_RE = re.compile(r"<[^>]+>")


def clean_bwb_annotation(text: str) -> str:
    if text.startswith("<BOOK") or text.startswith("</BOOK"):
        return ""
    if text.startswith("<CHAPTER") or text.startswith("</CHAPTER"):
        return ""
    text = _BWB_TAG_RE.sub("", text)
    text = text.replace("{", "").replace("}", "")
    text = text.replace("<\\Q>", "").replace("</Q>", "")
    return " ".join(text.split())


def decode_utf8_with_cp1252_fallback(data: bytes) -> str:
    decoded = data.decode("utf-8", errors="surrogateescape")
    repaired: list[str] = []
    for char in decoded:
        codepoint = ord(char)
        if 0xDC80 <= codepoint <= 0xDCFF:
            repaired.append(bytes([codepoint - 0xDC00]).decode("cp1252", errors="replace"))
        else:
            repaired.append(char)
    return "".join(repaired)


def main() -> None:
    parser = argparse.ArgumentParser(description="Download and extract local corpora.")
    parser.add_argument(
        "corpora",
        nargs="*",
        help=f"Corpus keys to download. Known: {', '.join(sorted(CORPORA))}",
    )
    parser.add_argument("--store", default="data", help="Local corpus store directory.")
    parser.add_argument("--force", action="store_true", help="Redownload and re-extract.")
    parser.add_argument("--list", action="store_true", help="List known corpus keys.")
    parser.add_argument(
        "--local-path",
        help="Local dataset path for manual-ingest corpora such as BWB.",
    )
    args = parser.parse_args()

    if args.list:
        for key, spec in sorted(CORPORA.items()):
            print(f"{key}\t{spec.kind}\t{spec.display_name}\t{spec.url}")
            if spec.note:
                print(f"  {spec.note}")
        return

    keys = args.corpora or sorted(CORPORA)
    unknown = [key for key in keys if key not in CORPORA]
    if unknown:
        parser.error(f"Unknown corpora: {', '.join(unknown)}")

    store = CorpusStore(args.store)
    for key in keys:
        record = download_corpus(key, store, force=args.force, local_path=args.local_path)
        print(f"{record.key}: {record.name}")
        print(f"  zh: {record.zh_path}")
        print(f"  en: {record.en_path}")


if __name__ == "__main__":
    main()
