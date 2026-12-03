"""Tests for locked corpus manifest persistence."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from anki_builder_app.content.corpora import store as subject
from anki_builder_app.content.corpora.store import CorpusStore, InstalledCorpus


class CorpusStoreTests(unittest.TestCase):
    def test_manifest_recovers_and_normalizes_records(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            path = root / "manifest.json"
            path.write_text("{bad", encoding="utf-8")
            self.assertEqual(CorpusStore(root).load_manifest(), {})
            path.write_text("[]", encoding="utf-8")
            self.assertEqual(CorpusStore(root).load_manifest(), {})

            path.write_text(
                json.dumps(
                    {
                        "installed": {
                            "valid": _payload("valid", priority="4"),
                            "mismatch": _payload("other"),
                            "missing": {"key": "missing"},
                            "not-an-object": [],
                        }
                    }
                ),
                encoding="utf-8",
            )
            store = CorpusStore(root)

            loaded = store.load_manifest()
            loaded.clear()

            self.assertEqual(set(store.load_manifest()), {"valid"})
            self.assertEqual(store.load_manifest()["valid"].priority, 4)

    def test_save_manifest_is_atomic_and_creates_store_directories(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "corpora"
            store = CorpusStore(root)
            records = {
                "z-last": _record("z-last", priority=1),
                "a-first": _record("a-first", priority=2),
            }

            store.save_manifest(records)

            payload = json.loads(store.manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(list(payload["installed"]), ["a-first", "z-last"])
            self.assertEqual(store.load_manifest(), records)
            self.assertTrue(store.raw_dir.is_dir())
            self.assertTrue(store.extracted_dir.is_dir())
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_concurrent_record_install_preserves_every_corpus(self) -> None:
        with TemporaryDirectory() as temp_dir:
            store = CorpusStore(Path(temp_dir))
            records = [_record(f"corpus-{index}", priority=index) for index in range(30)]

            with ThreadPoolExecutor(max_workers=8) as executor:
                futures = [executor.submit(store.record_install, record) for record in records]
                for future in futures:
                    future.result()

            expected = {record.key for record in records}
            self.assertEqual(set(store.load_manifest()), expected)
            persisted = json.loads(store.manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(set(persisted["installed"]), expected)

    def test_corpora_missing_and_known_keys_use_the_manifest_snapshot(self) -> None:
        with TemporaryDirectory() as temp_dir:
            store = CorpusStore(Path(temp_dir))
            store.save_manifest(
                {
                    "low": _record("low", priority=1),
                    "high": _record("high", priority=9),
                }
            )

            self.assertEqual([corpus.name for corpus in store.corpora()], ["high", "low"])
            self.assertEqual([corpus.name for corpus in store.corpora(["low"])], ["low"])
            self.assertEqual(store.missing(["high", "absent"]), ["absent"])
            with patch.object(subject, "CORPORA", {"z": object(), "a": object()}):
                self.assertEqual(store.known_keys(), ["a", "z"])


def _record(key: str, *, priority: int) -> InstalledCorpus:
    return InstalledCorpus(
        key=key,
        name=key,
        zh_path=f"/{key}.zh",
        en_path=f"/{key}.en",
        priority=priority,
        url=f"https://example.invalid/{key}",
    )


def _payload(key: str, *, priority: int | str = 1) -> dict[str, object]:
    record = _record(key, priority=int(priority))
    return {
        "key": record.key,
        "name": record.name,
        "zh_path": record.zh_path,
        "en_path": record.en_path,
        "priority": priority,
        "url": record.url,
    }


if __name__ == "__main__":
    unittest.main()
