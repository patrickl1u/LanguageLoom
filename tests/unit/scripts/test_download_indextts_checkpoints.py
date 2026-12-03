"""Tests for revision-aware IndexTTS checkpoint publication."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import download_indextts_checkpoints as checkpoints


REVISION_A = "a" * 40
REVISION_B = "b" * 40


class DownloadIndexTtsCheckpointsTests(unittest.TestCase):
    def test_downloads_bootstraps_and_publishes_complete_manifest(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "releases" / REVISION_A
            calls: list[tuple[str, str, str]] = []
            bootstrapped: list[Path] = []

            def download(*, repo_id: str, revision: str, local_dir: str) -> None:
                calls.append((repo_id, revision, local_dir))
                _write_snapshot(local_dir=local_dir)
                cache_metadata = Path(local_dir) / ".cache" / "huggingface" / "meta"
                cache_metadata.parent.mkdir(parents=True)
                cache_metadata.write_text("ephemeral", encoding="utf-8")

            def bootstrap(staged_dir: Path) -> None:
                self.assertIn(".download-", staged_dir.name)
                self.assertFalse(
                    (staged_dir / checkpoints.W2V_MODEL_RELATIVE_DIR).exists()
                )
                bootstrapped.append(staged_dir)
                _write_auxiliary(staged_dir)

            self._run(target, download, bootstrap=bootstrap)

            manifest = json.loads(
                (target / checkpoints.MANIFEST_FILENAME).read_text(encoding="utf-8")
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(bootstrapped), 1)
            self.assertEqual(manifest["schema_version"], 2)
            self.assertEqual(manifest["repository"], "test/index-tts")
            self.assertEqual(manifest["revision"], REVISION_A)
            self.assertEqual(manifest["required_files"], ["config.yaml", "model.pth"])
            self.assertEqual(
                set(manifest["files"]),
                {
                    "config.yaml",
                    "model.pth",
                    "feat1.pt",
                    "qwen/config.json",
                    "hf_cache/bigvgan/config.json",
                    "hf_cache/w2v-bert-2.0/model.safetensors",
                },
            )
            self.assertEqual(manifest["files"]["model.pth"]["size"], 7)
            self.assertRegex(
                manifest["files"]["model.pth"]["sha256"],
                r"^[0-9a-f]{64}$",
            )
            self.assertFalse((target / ".cache").exists())

    def test_exact_verified_release_is_reused_without_download_or_bootstrap(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            self._run(target, _write_snapshot)

            self._run(
                target,
                lambda **_kwargs: self.fail("verified release was downloaded again"),
                bootstrap=lambda _path: self.fail("verified release was bootstrapped again"),
            )

    def test_corruption_of_any_runtime_file_forces_complete_replacement(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / REVISION_A
            self._run(target, _write_snapshot)
            (target / "feat1.pt").write_bytes(b"corrupt")

            self._run(target, _write_snapshot)

            self.assertEqual((target / "feat1.pt").read_bytes(), b"speaker")
            self.assertFalse(list(root.glob(f".{REVISION_A}.invalid-*")))

    def test_deleted_nested_runtime_file_forces_complete_replacement(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            self._run(target, _write_snapshot)
            (target / "qwen" / "config.json").unlink()

            self._run(target, _write_snapshot)

            self.assertEqual(
                (target / "qwen" / "config.json").read_bytes(),
                b"qwen-config",
            )

    def test_repo_change_invalidates_same_revision_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            self._run(target, _write_snapshot)
            self._run(target, _write_snapshot, repo_id="other/index-tts")

            manifest = json.loads(
                (target / checkpoints.MANIFEST_FILENAME).read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["repository"], "other/index-tts")
            self.assertFalse(list(target.parent.glob(f".{REVISION_A}.invalid-*")))

    def test_upgrade_preserves_prior_release_and_rollback_reuses_it(self) -> None:
        with TemporaryDirectory() as temp_dir:
            release_root = Path(temp_dir) / "releases"
            first = release_root / REVISION_A
            second = release_root / REVISION_B
            self._run(first, _write_snapshot, revision=REVISION_A)
            self._run(second, _write_snapshot, revision=REVISION_B)

            self._run(
                first,
                lambda **_kwargs: self.fail("rollback release was downloaded again"),
                revision=REVISION_A,
            )

            self.assertTrue((first / checkpoints.MANIFEST_FILENAME).is_file())
            self.assertTrue((second / checkpoints.MANIFEST_FILENAME).is_file())

    def test_failed_staged_download_preserves_existing_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            target.mkdir()
            (target / "legacy.txt").write_text("keep", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "missing or empty"):
                self._run(target, lambda **_kwargs: None)

            self.assertEqual((target / "legacy.txt").read_text(encoding="utf-8"), "keep")
            self.assertFalse(list(target.parent.glob(f".{REVISION_A}.invalid-*")))
            self.assertFalse(list(target.parent.glob(f".{REVISION_A}.download-*")))

    def test_failed_auxiliary_bootstrap_preserves_existing_directory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            self._run(target, _write_snapshot)
            original_manifest = (target / checkpoints.MANIFEST_FILENAME).read_bytes()
            (target / "feat1.pt").write_bytes(b"force-redownload")

            def fail_bootstrap(_path: Path) -> None:
                raise RuntimeError("auxiliary bootstrap failed")

            with self.assertRaisesRegex(RuntimeError, "auxiliary bootstrap failed"):
                self._run(target, _write_snapshot, bootstrap=fail_bootstrap)

            self.assertEqual((target / "feat1.pt").read_bytes(), b"force-redownload")
            self.assertEqual(
                (target / checkpoints.MANIFEST_FILENAME).read_bytes(),
                original_manifest,
            )

    def test_interrupted_publish_restores_prior_release_before_retry(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            target.mkdir()
            (target / "legacy.txt").write_text("keep", encoding="utf-8")
            quarantine = target.parent / f".{REVISION_A}.invalid-interrupted"
            target.replace(quarantine)

            def fail_bootstrap(_path: Path) -> None:
                raise RuntimeError("auxiliary bootstrap failed")

            with self.assertRaisesRegex(RuntimeError, "auxiliary bootstrap failed"):
                self._run(target, _write_snapshot, bootstrap=fail_bootstrap)

            self.assertEqual(
                (target / "legacy.txt").read_text(encoding="utf-8"),
                "keep",
            )
            self.assertFalse(quarantine.exists())

    def test_invalid_published_release_does_not_mask_verified_quarantine(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            self._run(target, _write_snapshot)
            original_manifest = (target / checkpoints.MANIFEST_FILENAME).read_bytes()
            quarantine = target.parent / f".{REVISION_A}.invalid-interrupted"
            target.replace(quarantine)
            target.mkdir()
            (target / "partial.bin").write_bytes(b"invalid-new-release")

            self._run(
                target,
                lambda **_kwargs: self.fail("verified quarantine was downloaded again"),
            )

            self.assertEqual(
                (target / checkpoints.MANIFEST_FILENAME).read_bytes(),
                original_manifest,
            )
            self.assertFalse((target / "partial.bin").exists())
            self.assertFalse(list(target.parent.glob(f".{REVISION_A}.invalid-*")))

    def test_orphan_staging_cleanup_is_scoped_to_exact_release(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / REVISION_A
            self._run(target, _write_snapshot)
            orphan = root / f".{REVISION_A}.download-killed"
            orphan.mkdir()
            (orphan / "large.bin").write_bytes(b"orphan")
            other_release_orphan = root / f".{REVISION_B}.download-killed"
            other_release_orphan.mkdir()
            (other_release_orphan / "keep.bin").write_bytes(b"keep")

            self._run(
                target,
                lambda **_kwargs: self.fail("verified release was downloaded again"),
            )

            self.assertFalse(orphan.exists())
            self.assertEqual(
                (other_release_orphan / "keep.bin").read_bytes(),
                b"keep",
            )

    def test_failed_post_publish_verification_restores_prior_release(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            target.mkdir()
            (target / "legacy.txt").write_text("keep", encoding="utf-8")
            real_matches = checkpoints._manifest_matches
            calls = 0

            def fail_published(*args, **kwargs) -> bool:
                nonlocal calls
                calls += 1
                if calls == 3:
                    return False
                return real_matches(*args, **kwargs)

            with patch.object(checkpoints, "_manifest_matches", side_effect=fail_published):
                with self.assertRaisesRegex(RuntimeError, "published.*did not verify"):
                    self._run(target, _write_snapshot)

            self.assertEqual((target / "legacy.txt").read_text(encoding="utf-8"), "keep")
            self.assertFalse(list(target.parent.glob(f".{REVISION_A}.invalid-*")))

    def test_verified_reuse_removes_stale_same_revision_quarantine(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            self._run(target, _write_snapshot)
            stale = target.parent / f".{REVISION_A}.invalid-stale"
            stale.mkdir()
            (stale / "large.bin").write_bytes(b"stale")

            self._run(target, lambda **_kwargs: self.fail("unexpected download"))

            self.assertFalse(stale.exists())

    def test_rejects_unsafe_empty_or_duplicate_required_file_configuration(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / REVISION_A
            for required in (
                "../model.pth",
                "/model.pth",
                ",",
                "model.pth,model.pth",
                r"nested\model.pth",
                ".cache/model.pth",
            ):
                with self.subTest(required=required), self.assertRaises(ValueError):
                    self._run(target, _write_snapshot, required_files=required)

    def test_rejects_mutable_or_malformed_model_revisions(self) -> None:
        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "release"
            for revision in (
                "main",
                "abc123",
                "A" * 40,
                "g" * 40,
                f" {REVISION_A}",
                f"{REVISION_A} ",
            ):
                with self.subTest(revision=revision), self.assertRaisesRegex(
                    ValueError,
                    "lowercase full 40-character",
                ):
                    self._run(target, _write_snapshot, revision=revision)

    def _run(
        self,
        target: Path,
        download,
        *,
        repo_id: str = "test/index-tts",
        revision: str = REVISION_A,
        required_files: str = "config.yaml,model.pth",
        bootstrap=None,
    ) -> None:
        environment = {
            "INDEXTTS_CHECKPOINT_DIR": str(target),
            "INDEXTTS_MODEL_REPO": repo_id,
            "INDEXTTS_MODEL_REVISION": revision,
            "INDEXTTS_REQUIRED_FILES": required_files,
            "HF_HOME": str(target.parent / ".hf-home"),
        }
        module = SimpleNamespace(snapshot_download=download)
        resolved_bootstrap = _write_auxiliary if bootstrap is None else bootstrap
        with patch.dict(os.environ, environment, clear=True), patch.dict(
            sys.modules,
            {"huggingface_hub": module},
        ), patch.object(
            checkpoints,
            "_bootstrap_auxiliary_models",
            side_effect=resolved_bootstrap,
        ):
            checkpoints.main()


def _write_snapshot(*, local_dir: str, **_kwargs) -> None:
    root = Path(local_dir)
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.yaml").write_bytes(b"config")
    (root / "model.pth").write_bytes(b"weights")
    (root / "feat1.pt").write_bytes(b"speaker")
    qwen = root / "qwen" / "config.json"
    qwen.parent.mkdir(parents=True, exist_ok=True)
    qwen.write_bytes(b"qwen-config")
    incomplete_w2v = root / "hf_cache" / "w2v-bert-2.0" / "config.json"
    incomplete_w2v.parent.mkdir(parents=True, exist_ok=True)
    incomplete_w2v.write_bytes(b"incomplete")


def _write_auxiliary(root: Path) -> None:
    auxiliary = root / "hf_cache" / "bigvgan" / "config.json"
    auxiliary.parent.mkdir(parents=True, exist_ok=True)
    auxiliary.write_bytes(b"bigvgan-config")
    w2v_weight = root / checkpoints.W2V_MODEL_RELATIVE_DIR / "model.safetensors"
    w2v_weight.parent.mkdir(parents=True, exist_ok=True)
    w2v_weight.write_bytes(b"w2v-weights")


if __name__ == "__main__":
    unittest.main()
