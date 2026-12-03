"""Tests for locked atomic JSON cache persistence."""

from __future__ import annotations

import json
import multiprocessing
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from anki_builder_app.persistence import json_cache as subject
from anki_builder_app.persistence.json_cache import LockedJsonCache, write_json_atomic


class LockedJsonCacheTests(unittest.TestCase):
    def test_warm_writes_reuse_normalized_state_but_observe_replacement_and_deletion(self):
        for bounded in (False, True):
            with self.subTest(bounded=bounded), TemporaryDirectory() as directory:
                path = Path(directory) / "cache.json"
                normalized = []

                def normalize(value, normalized=normalized):
                    normalized.append(value)
                    return _normalize_entries(value)

                cache = LockedJsonCache(path, normalize=normalize)
                def put(key, bounded=bounded, cache=cache):
                    if bounded:
                        cache.put_bounded(key, {"values": [key]}, max_entries=4)
                    else:
                        cache.put(key, {"values": [key]})
                put("one")
                put("two")
                self.assertEqual(len(normalized), 1)
                write_json_atomic(path, {"external": {"values": ["new"]}})
                put("three")
                self.assertEqual(set(cache.snapshot()), {"external", "three"})
                self.assertEqual(len(normalized), 2)
                path.unlink()
                put("four")
                self.assertEqual(cache.snapshot(), {"four": {"values": ["four"]}})
                self.assertEqual(len(normalized), 3)

    def test_mutating_serializer_failure_cannot_change_published_values(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            fail = False
            def serialize(entries):
                if fail:
                    entries["one"]["values"].append("damaged")
                    raise ValueError("serialization failed")
                return entries
            cache = LockedJsonCache(path, normalize=_normalize_entries, serialize=serialize)
            cache.put("one", {"values": ["original"]})
            before = path.read_bytes()
            fail = True
            with self.assertRaisesRegex(ValueError, "serialization failed"):
                cache.put("two", {"values": ["new"]})
            self.assertEqual(cache.snapshot(), {"one": {"values": ["original"]}})
            self.assertEqual(path.read_bytes(), before)

    def test_missing_invalid_and_non_object_files_normalize_to_empty(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            self.assertEqual(_cache(path).snapshot(), {})

            path.write_text("{bad", encoding="utf-8")
            self.assertEqual(_cache(path).snapshot(), {})

            path.write_text("[]", encoding="utf-8")
            self.assertEqual(_cache(path).snapshot(), {})

    def test_lookup_and_snapshot_return_defensive_copies(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache = _cache(Path(temp_dir) / "cache.json")
            cache.put("one", {"values": ["original"]})

            found, value = cache.lookup("one")
            self.assertTrue(found)
            assert value is not None
            value["values"].append("changed")
            snapshot = cache.snapshot()
            snapshot["one"]["values"].append("also changed")

            self.assertEqual(cache.lookup("one"), (True, {"values": ["original"]}))
            self.assertEqual(cache.lookup("missing"), (False, None))

    def test_replace_serializes_the_configured_document_shape(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "nested" / "manifest.json"
            cache = LockedJsonCache[dict[str, list[str]]](
                path,
                normalize=_normalize_manifest,
                serialize=lambda entries: {"installed": dict(entries)},
            )

            cache.replace({"general": {"values": ["one"]}})

            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"installed": {"general": {"values": ["one"]}}},
            )
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_concurrent_puts_preserve_every_entry(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            cache = _cache(path)

            with ThreadPoolExecutor(max_workers=8) as executor:
                futures = [
                    executor.submit(cache.put, str(index), {"values": [str(index)]})
                    for index in range(40)
                ]
                for future in futures:
                    future.result()

            self.assertEqual(set(cache.snapshot()), {str(index) for index in range(40)})
            self.assertEqual(
                set(json.loads(path.read_text(encoding="utf-8"))),
                {str(index) for index in range(40)},
            )

    def test_bounded_put_refreshes_existing_order_and_evicts_oldest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache = _cache(Path(temp_dir) / "cache.json")
            cache.put_bounded("one", {"values": ["1"]}, max_entries=2)
            cache.put_bounded("two", {"values": ["2"]}, max_entries=2)
            cache.put_bounded("one", {"values": ["updated"]}, max_entries=2)
            cache.put_bounded("three", {"values": ["3"]}, max_entries=2)

            self.assertEqual(
                cache.snapshot(),
                {
                    "one": {"values": ["updated"]},
                    "three": {"values": ["3"]},
                },
            )

    def test_bounded_put_requires_positive_bound_without_publishing(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache = _cache(Path(temp_dir) / "cache.json")

            with self.assertRaisesRegex(ValueError, "positive"):
                cache.put_bounded("one", {"values": ["1"]}, max_entries=0)

            self.assertEqual(cache.snapshot(), {})

    def test_cross_process_puts_preserve_every_entry_and_refresh_stale_instances(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            observing_cache = _cache(path)
            self.assertEqual(observing_cache.snapshot(), {})
            context = multiprocessing.get_context("spawn")
            processes = [
                context.Process(
                    target=_write_cache_entries,
                    args=(str(path), f"worker-{worker}", 20),
                )
                for worker in range(4)
            ]

            for process in processes:
                process.start()
            for process in processes:
                process.join(15)
                self.assertEqual(process.exitcode, 0)

            snapshot = observing_cache.snapshot()
            self.assertEqual(len(snapshot), 80)
            self.assertEqual(
                set(snapshot),
                {
                    f"worker-{worker}-{index}"
                    for worker in range(4)
                    for index in range(20)
                },
            )

    def test_failed_atomic_replace_preserves_file_and_memory_state(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            cache = _cache(path)
            cache.put("preserved", {"values": ["old"]})
            original = path.read_text(encoding="utf-8")

            with patch.object(subject.os, "replace", side_effect=OSError("publish failed")):
                with self.assertRaisesRegex(OSError, "publish failed"):
                    cache.put("lost", {"values": ["new"]})

            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(cache.snapshot(), {"preserved": {"values": ["old"]}})
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_failed_temporary_file_open_closes_descriptor_and_removes_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            with (
                patch.object(subject.os, "fdopen", side_effect=OSError("open failed")),
                patch.object(subject.os, "close", wraps=subject.os.close) as close,
            ):
                with self.assertRaisesRegex(OSError, "open failed"):
                    write_json_atomic(path, {"entry": "value"})

            close.assert_called_once()
            self.assertFalse(path.exists())
            self.assertEqual(list(path.parent.glob("*.tmp")), [])


def _cache(path: Path) -> LockedJsonCache[dict[str, list[str]]]:
    return LockedJsonCache(path, normalize=_normalize_entries)


def _normalize_entries(value: object) -> dict[str, dict[str, list[str]]]:
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): {"values": [str(item) for item in entry.get("values", [])]}
        for key, entry in value.items()
        if isinstance(entry, Mapping) and isinstance(entry.get("values"), list)
    }


def _normalize_manifest(value: object) -> dict[str, dict[str, list[str]]]:
    if not isinstance(value, Mapping):
        return {}
    return _normalize_entries(value.get("installed"))


def _write_cache_entries(path: str, prefix: str, count: int) -> None:
    cache = _cache(Path(path))
    for index in range(count):
        cache.put(
            f"{prefix}-{index}",
            {"values": [str(index)]},
        )


if __name__ == "__main__":
    unittest.main()
