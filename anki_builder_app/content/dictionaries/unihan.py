"""Instance-owned Unihan variant download and lookup."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import (
    ExternalHttpByteStream,
    ExternalHttpClient,
    ExternalHttpRequest,
)


UNIHAN_FILE = "Unihan_Variants.txt"
UNIHAN_URL = "https://www.unicode.org/Public/UCD/latest/ucd/Unihan.zip"
UNIHAN_PROVIDER_ID = "unihan"
BMP_MAX = 0xFFFF

UNIHAN_VARIANT_FIELDS = {
    "kTraditionalVariant",
    "kSimplifiedVariant",
    "kZVariant",
    "kSemanticVariant",
    "kSpecializedSemanticVariant",
}

STRICT_DUPLICATE_FIELDS = {
    "kTraditionalVariant",
    "kTraditionalVariant_reverse",
    "kSimplifiedVariant",
    "kSimplifiedVariant_reverse",
    "kZVariant",
    "kZVariant_reverse",
}


@dataclass(frozen=True)
class UnihanSettings:
    """Configured Unihan archive and transport settings."""

    zip_path: Path
    download_timeout_seconds: float

    def __post_init__(self) -> None:
        if self.download_timeout_seconds <= 0:
            raise ValueError("Unihan download_timeout_seconds must be positive")


class UnihanSource:
    """Load and query one configured Unihan variant archive."""

    def __init__(self, settings: UnihanSettings, http_client: ExternalHttpClient) -> None:
        self.settings = settings
        self._http_client = http_client
        self._index: dict[str, dict[str, list[str]]] | None = None
        self._lock = threading.RLock()

    def ensure_archive(self) -> None:
        """Download the configured Unihan ZIP if it is missing."""

        target = self.settings.zip_path
        with self._lock:
            if target.exists():
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            print(f"Downloading {UNIHAN_URL} ...")
            request = ExternalHttpRequest(
                provider_id=UNIHAN_PROVIDER_ID,
                operation="archive_download",
                method="GET",
                url=UNIHAN_URL,
                timeout_seconds=self.settings.download_timeout_seconds,
                accepted_statuses=frozenset({200}),
            )
            with self._http_client.open_stream(request) as stream:
                total = _response_content_length(stream)
                downloaded = 0
                descriptor, temporary_name = tempfile.mkstemp(
                    prefix=f".{target.name}.",
                    suffix=".tmp",
                    dir=target.parent,
                )
                temporary = Path(temporary_name)
                try:
                    with os.fdopen(descriptor, "wb") as file_obj:
                        for chunk in stream.iter_bytes(chunk_size=65536):
                            file_obj.write(chunk)
                            downloaded += len(chunk)
                            if total:
                                print(f"  {downloaded / total * 100:.1f}%", end="\r")
                        file_obj.flush()
                        os.fsync(file_obj.fileno())
                    os.replace(temporary, target)
                finally:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                    temporary.unlink(missing_ok=True)
            print(f"\nSaved {target} ({downloaded:,} bytes)")

    def load(self) -> dict[str, dict[str, list[str]]]:
        """Return the cached Unihan variant index."""

        with self._lock:
            if self._index is not None:
                return self._index
            self.ensure_archive()
            forward: dict[str, dict[str, list[str]]] = {}
            with zipfile.ZipFile(self.settings.zip_path) as archive:
                with archive.open(UNIHAN_FILE) as file_obj:
                    for raw_line in file_obj:
                        line = raw_line.decode("utf-8").strip()
                        if not line or line.startswith("#"):
                            continue
                        parts = line.split("\t")
                        if len(parts) != 3:
                            continue
                        cp, field, value = parts
                        if field not in UNIHAN_VARIANT_FIELDS:
                            continue
                        chars = _parse_unihan_targets(value)
                        if not chars:
                            continue
                        ch = _cp_to_char(cp)
                        if ord(ch) > BMP_MAX:
                            continue
                        forward.setdefault(ch, {}).setdefault(field, [])
                        for char in chars:
                            if char not in forward[ch][field]:
                                forward[ch][field].append(char)

            index: dict[str, dict[str, list[str]]] = {key: dict(value) for key, value in forward.items()}
            for source_ch, fields in forward.items():
                for field, targets in fields.items():
                    reverse_field = f"{field}_reverse"
                    for target_ch in targets:
                        index.setdefault(target_ch, {}).setdefault(reverse_field, [])
                        if source_ch not in index[target_ch][reverse_field]:
                            index[target_ch][reverse_field].append(source_ch)

            self._index = index
            print(f"Loaded Unihan: {len(index):,} characters indexed")
            return index

    def char_variants(self, ch: str) -> set[str]:
        """Return Unihan variants for one character."""

        variants = {
            value
            for chars in self.load().get(ch, {}).values()
            for value in chars
            if value != ch
        }
        return variants - {ch}

    def is_strict_glyph_variant(self, ch: str, variant_ch: str) -> bool:
        """Return whether Unihan marks a strict duplicate relation."""

        return any(
            field in STRICT_DUPLICATE_FIELDS and variant_ch in chars
            for field, chars in self.load().get(ch, {}).items()
        )


def _response_content_length(stream: ExternalHttpByteStream) -> int:
    value = stream.header("content-length")
    if value in {None, ""}:
        return 0
    try:
        content_length = int(value)
    except (TypeError, ValueError) as exc:
        raise ExternalCallError(
            provider_id=UNIHAN_PROVIDER_ID,
            operation="archive_download",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message="Unihan archive download returned an invalid content-length header",
            retryable=False,
        ) from exc
    if content_length < 0:
        raise ExternalCallError(
            provider_id=UNIHAN_PROVIDER_ID,
            operation="archive_download",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message="Unihan archive download returned a negative content-length header",
            retryable=False,
        )
    return content_length


def _cp_to_char(cp: str) -> str:
    return chr(int(cp[2:], 16))


def _parse_unihan_targets(raw: str) -> list[str]:
    chars: list[str] = []
    for part in raw.strip().split():
        cp = part.split("<")[0].strip()
        if re.match(r"U\+[0-9A-Fa-f]+", cp):
            char = _cp_to_char(cp)
            if ord(char) <= BMP_MAX:
                chars.append(char)
    return chars
