from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from anki_builder_app.content.dictionaries import unihan
from anki_builder_app.content.dictionaries.unihan import UnihanSettings, UnihanSource
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind


class _ByteStream:
    status_code = 200

    def __init__(
        self,
        chunks: Iterable[bytes],
        *,
        headers: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self._chunks = chunks
        self._headers = headers
        self.chunk_sizes: list[int] = []
        self.closed = False

    def header(self, name: str) -> str | None:
        folded = name.casefold()
        return next(
            (value for key, value in self._headers if key.casefold() == folded),
            None,
        )

    def iter_bytes(self, *, chunk_size: int) -> Iterator[bytes]:
        self.chunk_sizes.append(chunk_size)
        yield from self._chunks


class _StreamingHttpClient:
    def __init__(self, stream: _ByteStream) -> None:
        self.stream = stream
        self.requests: list[object] = []

    @contextmanager
    def open_stream(self, request: object) -> Iterator[_ByteStream]:
        self.requests.append(request)
        try:
            yield self.stream
        finally:
            self.stream.closed = True


class UnihanTests(unittest.TestCase):
    def test_source_requires_explicit_valid_settings(self) -> None:
        with self.assertRaises(TypeError):
            UnihanSource(UnihanSettings(Path("Unihan.zip"), 1))  # type: ignore[call-arg]
        with self.assertRaisesRegex(ValueError, "timeout"):
            UnihanSettings(Path("Unihan.zip"), 0)

    def test_source_indexes_forward_and_reverse_variant_fields(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "Unihan.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    unihan.UNIHAN_FILE,
                    "# comment\n"
                    "bad line\n"
                    "U+9AD4\tkSimplifiedVariant\tU+4F53\n"
                    "U+4F53\tkTraditionalVariant\tU+9AD4 U+2A700\n"
                    "U+9AD4\tkDefinition\tbody\n",
                )

            index = UnihanSource(UnihanSettings(path, 60), Mock()).load()

        self.assertEqual(index["\u9ad4"]["kSimplifiedVariant"], ["\u4f53"])
        self.assertEqual(index["\u4f53"]["kSimplifiedVariant_reverse"], ["\u9ad4"])
        self.assertEqual(index["\u4f53"]["kTraditionalVariant"], ["\u9ad4"])
        self.assertNotIn("kDefinition", index["\u9ad4"])

    def test_source_reuses_instance_cache_for_variant_queries(self) -> None:
        source = UnihanSource(UnihanSettings(Path("unused"), 60), Mock())
        source._index = {
            "\u9ad4": {
                "kSimplifiedVariant": ["\u4f53", "\u9ad4"],
                "kSemanticVariant": ["\u8ec6"],
            },
            "\u8ec6": {"kSemanticVariant_reverse": ["\u9ad4"]},
        }

        self.assertEqual(source.char_variants("\u9ad4"), {"\u4f53", "\u8ec6"})
        self.assertTrue(source.is_strict_glyph_variant("\u9ad4", "\u4f53"))
        self.assertFalse(source.is_strict_glyph_variant("\u9ad4", "\u8ec6"))

    def test_source_downloads_missing_archive_through_neutral_stream(self) -> None:
        stream = _ByteStream(
            (b"abc", b"def"),
            headers=(("content-length", "6"),),
        )
        http_client = _StreamingHttpClient(stream)
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "data" / "Unihan.zip"
            source = UnihanSource(UnihanSettings(target, 7.5), http_client)
            with patch("builtins.print"):
                source.ensure_archive()
                source.ensure_archive()

            self.assertEqual(target.read_bytes(), b"abcdef")
            self.assertEqual(len(http_client.requests), 1)
            request = http_client.requests[0]
            self.assertEqual(request.provider_id, "unihan")
            self.assertEqual(request.operation, "archive_download")
            self.assertEqual(request.url, unihan.UNIHAN_URL)
            self.assertEqual(request.timeout_seconds, 7.5)
            self.assertEqual(stream.chunk_sizes, [65536])
            self.assertTrue(stream.closed)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])

    def test_failed_download_does_not_publish_partial_archive(self) -> None:
        def chunks() -> Iterator[bytes]:
            yield b"partial"
            raise RuntimeError("download interrupted")

        stream = _ByteStream(chunks())
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "Unihan.zip"
            source = UnihanSource(
                UnihanSettings(target, 5),
                _StreamingHttpClient(stream),
            )

            with patch("builtins.print"), self.assertRaisesRegex(
                RuntimeError,
                "interrupted",
            ):
                source.ensure_archive()

            self.assertFalse(target.exists())
            self.assertEqual(list(target.parent.glob("*.tmp")), [])
            self.assertTrue(stream.closed)

    def test_typed_mid_stream_failure_does_not_publish_partial_archive(self) -> None:
        failure = ExternalCallError(
            provider_id="unihan",
            operation="archive_download",
            kind=ExternalCallFailureKind.TIMEOUT,
            message="slow",
            retryable=True,
        )

        def chunks() -> Iterator[bytes]:
            yield b"partial"
            raise failure

        stream = _ByteStream(chunks())
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "Unihan.zip"
            source = UnihanSource(
                UnihanSettings(target, 5),
                _StreamingHttpClient(stream),
            )

            with patch("builtins.print"), self.assertRaises(ExternalCallError) as raised:
                source.ensure_archive()

            self.assertIs(raised.exception, failure)
            self.assertFalse(target.exists())
            self.assertEqual(list(target.parent.glob("*.tmp")), [])
            self.assertTrue(stream.closed)

    def test_invalid_content_length_is_typed_and_exits_stream(self) -> None:
        for content_length in ("invalid", "-1"):
            with self.subTest(content_length=content_length), TemporaryDirectory() as temp_dir:
                target = Path(temp_dir) / "Unihan.zip"
                stream = _ByteStream(
                    (),
                    headers=(("content-length", content_length),),
                )
                source = UnihanSource(
                    UnihanSettings(target, 5),
                    _StreamingHttpClient(stream),
                )

                with patch("builtins.print"), self.assertRaises(
                    ExternalCallError
                ) as raised:
                    source.ensure_archive()

                self.assertEqual(
                    raised.exception.kind,
                    ExternalCallFailureKind.INVALID_RESPONSE,
                )
                self.assertFalse(raised.exception.retryable)
                self.assertTrue(stream.closed)
                self.assertFalse(target.exists())
                self.assertEqual(list(target.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
