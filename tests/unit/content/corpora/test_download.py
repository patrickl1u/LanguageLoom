from __future__ import annotations

import io
import shutil
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.content.corpora import download as download_module
from anki_builder_app.content.corpora.download import (
    clean_bwb_annotation,
    csv_text_cell,
    decode_utf8_with_cp1252_fallback,
    download_corpus,
    download_file,
    find_opus_pair,
    iter_bwb_file_pairs,
    iter_parallel_lines,
    process_bwb_local,
    process_mac_tsvs,
    split_parallel_segment_line,
)
from anki_builder_app.content.corpora.registry import OpusMosesCorpusSpec
from anki_builder_app.content.corpora.store import CorpusStore


class CorpusDownloadProcessingTests(unittest.TestCase):
    def test_find_opus_pair_matches_suffixes_and_reports_missing_pairs(self) -> None:
        spec = OpusMosesCorpusSpec(
            key="ted2020",
            display_name="TED2020",
            url="https://example.invalid/ted.zip",
            zh_suffix="zh_cn",
            en_suffix="en",
        )
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            nested = root / "nested"
            nested.mkdir()
            zh_path = nested / "sample.zh_cn"
            en_path = nested / "sample.en"
            zh_path.write_text("\u4f60\u597d\n", encoding="utf-8")
            en_path.write_text("hello\n", encoding="utf-8")

            self.assertEqual(find_opus_pair(root, spec), (zh_path, en_path))

            en_path.unlink()
            with self.assertRaisesRegex(FileNotFoundError, "Could not find aligned"):
                find_opus_pair(root, spec)

    def test_process_mac_tsvs_dedupes_and_repairs_cp1252_surrogates(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tsv_dir = root / "archive" / "tsv"
            tsv_dir.mkdir(parents=True)
            raw = (
                "\u4f60\u597d\tHello   world\n"
                "\u4f60\u597d\tHello world\n"
                "\tmissing zh\n"
                "missing en\t\n"
            ).encode("utf-8") + b"\x93quote\x94\tSmart quote\n"
            (tsv_dir / "sample.tsv").write_bytes(raw)

            zh_path, en_path = process_mac_tsvs(root, root / "processed")

            self.assertEqual(
                zh_path.read_text(encoding="utf-8").splitlines(),
                ["\u4f60\u597d", "\u201cquote\u201d"],
            )
            self.assertEqual(
                en_path.read_text(encoding="utf-8").splitlines(),
                ["Hello world", "Smart quote"],
            )

    def test_process_mac_tsvs_skips_short_rows(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tsv_dir = root / "archive" / "tsv"
            tsv_dir.mkdir(parents=True)
            (tsv_dir / "sample.tsv").write_text(
                "only-one-column\n\u4f60\u597d\thello\n",
                encoding="utf-8",
            )

            zh_path, en_path = process_mac_tsvs(root, root / "processed")

            self.assertEqual(zh_path.read_text(encoding="utf-8"), "\u4f60\u597d\n")
            self.assertEqual(en_path.read_text(encoding="utf-8"), "hello\n")

    def test_process_mac_tsvs_requires_tsv_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(FileNotFoundError, "Could not find MAC TSV"):
                process_mac_tsvs(Path(temp_dir), Path(temp_dir) / "processed")

    def test_process_bwb_local_supports_common_pair_shapes_and_deduping(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            local = root / "local"
            book = local / "Book1"
            book.mkdir(parents=True)
            (book / "1.chs_re.an.txt").write_text(
                "<BOOK id='1'>\n"
                "\u4f60\u597d<sep>{\u52d9\u5be6}<tag>\n"
                "\u4f60\u597d<sep>{\u52d9\u5be6}<tag>\n",
                encoding="utf-8",
            )
            (book / "1.ref_re.an.txt").write_text(
                "<BOOK id='1'>\nhello<sep>pragmatic\nhello<sep>pragmatic\n",
                encoding="utf-8",
            )
            (local / "train.zh").write_text("\u53e6\u4e00\u53e5\n", encoding="utf-8")
            (local / "train.en").write_text("another sentence\n", encoding="utf-8")

            zh_path, en_path = process_bwb_local(local, root / "processed", dedupe=True)

            self.assertEqual(
                zh_path.read_text(encoding="utf-8").splitlines(),
                ["\u4f60\u597d", "\u52d9\u5be6", "\u53e6\u4e00\u53e5"],
            )
            self.assertEqual(
                en_path.read_text(encoding="utf-8").splitlines(),
                ["hello", "pragmatic", "another sentence"],
            )

    def test_process_bwb_local_reports_missing_or_unpaired_input(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with self.assertRaisesRegex(FileNotFoundError, "does not exist"):
                process_bwb_local(root / "missing", root / "processed")

            empty = root / "empty"
            empty.mkdir()
            with self.assertRaisesRegex(FileNotFoundError, "Could not find local literary corpus pairs"):
                process_bwb_local(empty, root / "processed")

    def test_bwb_pair_discovery_ignores_macosx_artifacts(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            valid = root / "valid"
            ignored = root / "__MACOSX"
            valid.mkdir()
            ignored.mkdir()
            (valid / "sample.chs").write_text("\u4f60\u597d\n", encoding="utf-8")
            (valid / "sample.enu").write_text("hello\n", encoding="utf-8")
            (ignored / "bad.chs").write_text("\u932f\n", encoding="utf-8")
            (ignored / "bad.enu").write_text("bad\n", encoding="utf-8")

            pairs = iter_bwb_file_pairs(root)

            self.assertEqual(pairs, [(valid / "sample.chs", valid / "sample.enu")])

    def test_parallel_line_helpers_handle_csv_tokens_and_segment_splits(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            zh_path = root / "parallel.zh"
            en_path = root / "parallel.en"
            zh_path.write_text("\u4f60\u597d<sep>\u52d9\u5be6\nplain\n", encoding="utf-8")
            en_path.write_text("hello<sep>pragmatic\nplain en\n", encoding="utf-8")

            self.assertEqual(
                list(iter_parallel_lines(zh_path, en_path)),
                [("\u4f60\u597d", "hello"), ("\u52d9\u5be6", "pragmatic"), ("plain\n", "plain en\n")],
            )
            self.assertEqual(split_parallel_segment_line(" a <sep> <sep> b "), ["a", "b"])
            self.assertEqual(csv_text_cell(["id", "x", "zh", "['你', '好']"]), "\u4f60\u597d")
            self.assertEqual(csv_text_cell(["id", "x", "en", "['hello', 'world']"]), "hello world")
            self.assertEqual(csv_text_cell(["id", "x", "en", "not-python"]), "not-python")
            self.assertEqual(csv_text_cell(["only"]), "only")
            self.assertEqual(csv_text_cell(["a", "b"]), "b")

    def test_annotation_and_decoding_helpers(self) -> None:
        self.assertEqual(clean_bwb_annotation("<BOOK id='1'>"), "")
        self.assertEqual(clean_bwb_annotation("</CHAPTER>"), "")
        self.assertEqual(
            clean_bwb_annotation("{\u52d9\u5be6}<tag>  text"),
            "\u52d9\u5be6 text",
        )
        self.assertEqual(
            decode_utf8_with_cp1252_fallback(b"\x93quoted\x94"),
            "\u201cquoted\u201d",
        )

    def test_download_file_writes_response_body(self) -> None:
        class FakeUrlResponse:
            def __enter__(self):
                return io.BytesIO(b"archive")

            def __exit__(self, exc_type, exc, traceback) -> None:
                return None

        with TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "raw" / "sample.zip"
            with patch(
                "anki_builder_app.content.corpora.download.urllib.request.urlopen",
                return_value=FakeUrlResponse(),
            ) as urlopen:
                download_file("https://example.invalid/sample.zip", destination)

            self.assertEqual(destination.read_bytes(), b"archive")
            urlopen.assert_called_once_with("https://example.invalid/sample.zip")

    def test_download_corpus_reuses_manifest_and_processes_local_bwb(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            local = root / "local"
            local.mkdir()
            (local / "train.zh").write_text("\u4f60\u597d\n", encoding="utf-8")
            (local / "train.en").write_text("hello\n", encoding="utf-8")
            store = CorpusStore(root / "store")

            first = download_corpus("bwb", store, local_path=str(local))
            second = download_corpus("bwb", store)

            self.assertEqual(first, second)
            self.assertEqual(Path(first.zh_path).read_text(encoding="utf-8"), "\u4f60\u597d\n")
            with self.assertRaisesRegex(ValueError, "Pass --local-path"):
                download_corpus("guofeng", CorpusStore(root / "other"))

    def test_download_corpus_extracts_zip_and_saves_manifest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_zip = root / "source.zip"
            with zipfile.ZipFile(source_zip, "w") as archive:
                archive.writestr("corpus/sample.zh_cn", "\u4f60\u597d\n")
                archive.writestr("corpus/sample.en", "hello\n")

            def fake_download(_url: str, destination: Path) -> None:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_zip, destination)

            store = CorpusStore(root / "store")
            with patch("anki_builder_app.content.corpora.download.download_file", fake_download):
                record = download_corpus("ted2020", store)

            self.assertEqual(record.key, "ted2020")
            self.assertTrue(Path(record.zh_path).is_file())
            self.assertTrue(Path(record.en_path).is_file())
            self.assertIn("ted2020", store.load_manifest())

    def test_download_corpus_force_replaces_extract_dir_and_handles_mac_zip(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_zip = root / "source.zip"
            with zipfile.ZipFile(source_zip, "w") as archive:
                archive.writestr("mac-main/tsv/chapter.tsv", "\u4f60\u597d\thello\n")

            def fake_download(_url: str, destination: Path) -> None:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_zip, destination)

            store = CorpusStore(root / "store")
            stale = store.extracted_dir / "mac" / "stale.txt"
            stale.parent.mkdir(parents=True)
            stale.write_text("stale", encoding="utf-8")

            with patch("anki_builder_app.content.corpora.download.download_file", fake_download):
                record = download_corpus("mac", store, force=True)

            self.assertFalse(stale.exists())
            self.assertEqual(Path(record.zh_path).read_text(encoding="utf-8"), "\u4f60\u597d\n")
            self.assertEqual(Path(record.en_path).read_text(encoding="utf-8"), "hello\n")

    def test_main_lists_corpora_rejects_unknown_and_processes_selected_key(self) -> None:
        spec = OpusMosesCorpusSpec(
            key="tiny",
            display_name="Tiny Corpus",
            url="https://example.invalid/tiny.zip",
            zh_suffix="zh",
            note="note text",
        )
        record = type(
            "Record",
            (),
            {
                "key": "tiny",
                "name": "Tiny Corpus",
                "zh_path": "/tmp/tiny.zh",
                "en_path": "/tmp/tiny.en",
            },
        )()

        with patch.object(download_module, "CORPORA", {"tiny": spec}):
            with patch("sys.argv", ["download.py", "--list"]):
                with patch("builtins.print") as printed:
                    download_module.main()
            printed.assert_any_call("tiny\topus_moses\tTiny Corpus\thttps://example.invalid/tiny.zip")
            printed.assert_any_call("  note text")

            with patch("sys.argv", ["download.py", "missing"]):
                with patch("sys.stderr", io.StringIO()):
                    with self.assertRaises(SystemExit):
                        download_module.main()

            with patch("sys.argv", ["download.py", "--store", "/tmp/store", "--force", "tiny"]):
                with patch.object(download_module, "download_corpus", return_value=record) as downloader:
                    with patch("builtins.print") as printed:
                        download_module.main()

            downloader.assert_called_once()
            self.assertTrue(downloader.call_args.kwargs["force"])
            printed.assert_any_call("tiny: Tiny Corpus")


if __name__ == "__main__":
    unittest.main()
