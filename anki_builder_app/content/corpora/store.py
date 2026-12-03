from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from anki_builder_app.persistence.json_cache import LockedJsonCache

from .corpora import AlignedTextCorpus
from .registry import CORPORA


@dataclass(frozen=True)
class InstalledCorpus:
    key: str
    name: str
    zh_path: str
    en_path: str
    priority: int
    url: str


class CorpusStore:
    def __init__(self, root: str | Path = "data") -> None:
        self.root = Path(root)
        self.raw_dir = self.root / "raw"
        self.extracted_dir = self.root / "extracted"
        self.manifest_path = self.root / "manifest.json"
        self._manifest = LockedJsonCache[InstalledCorpus](
            self.manifest_path,
            normalize=_normalize_manifest,
            serialize=_serialize_manifest,
        )

    def ensure_dirs(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.extracted_dir.mkdir(parents=True, exist_ok=True)

    def load_manifest(self) -> dict[str, InstalledCorpus]:
        return self._manifest.snapshot()

    def save_manifest(self, installed: dict[str, InstalledCorpus]) -> None:
        self.ensure_dirs()
        self._manifest.replace(installed)

    def record_install(self, corpus: InstalledCorpus) -> None:
        """Atomically add or replace one installed corpus record."""

        self.ensure_dirs()
        self._manifest.put(corpus.key, corpus)

    def corpora(self, keys: list[str] | None = None) -> list[AlignedTextCorpus]:
        installed = self.load_manifest()
        selected = list(installed.values())
        if keys:
            selected = [installed[key] for key in keys if key in installed]

        ordered = sorted(selected, key=lambda item: item.priority, reverse=True)
        return [
            AlignedTextCorpus(
                zh_path=item.zh_path,
                en_path=item.en_path,
                name=item.name,
            )
            for item in ordered
        ]

    def missing(self, keys: list[str]) -> list[str]:
        installed = self.load_manifest()
        return [key for key in keys if key not in installed]

    def known_keys(self) -> list[str]:
        return sorted(CORPORA)


def _normalize_manifest(value: object) -> dict[str, InstalledCorpus]:
    if not isinstance(value, Mapping):
        return {}
    installed = value.get("installed")
    if not isinstance(installed, Mapping):
        return {}
    normalized: dict[str, InstalledCorpus] = {}
    for key, payload in installed.items():
        if not isinstance(key, str) or not isinstance(payload, Mapping):
            continue
        try:
            corpus = InstalledCorpus(
                key=str(payload["key"]),
                name=str(payload["name"]),
                zh_path=str(payload["zh_path"]),
                en_path=str(payload["en_path"]),
                priority=int(payload["priority"]),
                url=str(payload["url"]),
            )
        except (KeyError, TypeError, ValueError):
            continue
        if corpus.key == key:
            normalized[key] = corpus
    return normalized


def _serialize_manifest(installed: Mapping[str, InstalledCorpus]) -> object:
    return {
        "installed": {
            key: asdict(value)
            for key, value in sorted(installed.items(), key=lambda item: item[0])
        }
    }
