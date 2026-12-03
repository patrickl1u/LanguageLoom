from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from anki_builder_app.content.auto_split.hanlp_analyzer import (
    HANLP_BUNDLE_CHARACTER_TABLE_PATH,
    HANLP_BUNDLE_ELECTRA_PATH,
    HANLP_BUNDLE_SCHEMA_VERSION,
    HanLPAutoSplitIdentityMismatchError,
    HanLPAutoSplitUnavailableError,
    VerifiedHanLPAutoSplitAnalyzer,
    sha256_artifact,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)


class _Pipeline:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, sentences: list[str], *, tasks: list[str]) -> dict[str, object]:
        self.calls += 1
        return {
            "tok/fine": [["\u8a5e", "\u5f88", "\u91cd\u8981", "\u3002"]],
            "pos/ctb": [["NN", "AD", "VA", "PU"]],
            "srl": [[[["\u8a5e", "ARG0"], ["\u91cd\u8981", "PRED"]]]],
        }


class VerifiedHanLPAutoSplitAnalyzerTests(unittest.TestCase):
    def test_verified_local_artifact_loads_once_and_maps_tokens(self) -> None:
        with TemporaryDirectory() as temp_dir:
            artifact = Path(temp_dir) / "model.bin"
            release = _write_bundle(artifact)
            pipeline = _Pipeline()
            loads: list[Path] = []
            release = replace(release, hanlp_analyzer_identity="hanlp-test")
            analyzer = VerifiedHanLPAutoSplitAnalyzer(
                artifact,
                release,
                pipeline_loader=lambda path: loads.append(path) or pipeline,
            )

            first = analyzer.analyze(
                "\u8a5e\u5f88\u91cd\u8981\u3002",
                deadline_monotonic=time.monotonic() + 2,
            )
            analyzer.prepare(deadline_monotonic=time.monotonic() + 2)

            self.assertEqual(loads, [artifact])
            self.assertEqual(pipeline.calls, 1)
            self.assertEqual(first.analyzer_identity, "hanlp-test")
            self.assertEqual(
                [token.text for token in first.tokens],
                ["\u8a5e", "\u5f88", "\u91cd\u8981", "\u3002"],
            )
            self.assertEqual(first.tokens[0].start, 0)
            self.assertEqual(first.roles[0].predicate, "\u91cd\u8981")

    def test_missing_or_mismatched_artifact_never_invokes_loader(self) -> None:
        calls: list[Path] = []
        with TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing"
            mismatch = Path(temp_dir) / "bundle"
            release = _write_bundle(mismatch)
            (mismatch / "model" / "model.pt").write_bytes(b"changed")
            for path, policy, error in (
                (
                    missing,
                    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
                    HanLPAutoSplitUnavailableError,
                ),
                (mismatch, release, HanLPAutoSplitIdentityMismatchError),
            ):
                with self.subTest(path=path), self.assertRaises(error):
                    VerifiedHanLPAutoSplitAnalyzer(
                        path,
                        policy,
                        pipeline_loader=lambda value: (
                            calls.append(value) or _Pipeline()
                        ),
                    ).prepare(deadline_monotonic=time.monotonic() + 2)
        self.assertEqual(calls, [])

    def test_loader_and_pipeline_returns_after_deadline_fail_closed(self) -> None:
        for late_stage in ("loader", "pipeline"):
            with self.subTest(late_stage=late_stage), TemporaryDirectory() as temp_dir:
                artifact = Path(temp_dir) / "bundle"
                release = _write_bundle(artifact)
                now = [10.0]
                pipeline = _Pipeline()

                def loader(
                    _path: Path,
                    *,
                    stage: str = late_stage,
                    clock: list[float] = now,
                    loaded: _Pipeline = pipeline,
                ) -> _Pipeline:
                    if stage == "loader":
                        clock[0] = 12.0
                    return loaded

                def run_pipeline(
                    sentences: list[str],
                    *,
                    tasks: list[str],
                    stage: str = late_stage,
                    clock: list[float] = now,
                    loaded: _Pipeline = pipeline,
                ):
                    if stage == "pipeline":
                        clock[0] = 12.0
                    return loaded(sentences, tasks=tasks)

                analyzer = VerifiedHanLPAutoSplitAnalyzer(
                    artifact,
                    release,
                    pipeline_loader=(
                        loader if late_stage == "loader" else lambda _path: run_pipeline
                    ),
                )
                with (
                    patch(
                        "anki_builder_app.content.auto_split.hanlp_analyzer.time.monotonic",
                        side_effect=lambda clock=now: clock[0],
                    ),
                    self.assertRaises(TimeoutError),
                ):
                    analyzer.analyze(
                        "詞很重要。",
                        deadline_monotonic=11.0,
                    )

    def test_directory_identity_includes_paths_and_file_contents(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "a").mkdir()
            (root / "a" / "model").write_bytes(b"one")
            first = sha256_artifact(root)
            (root / "a" / "model").write_bytes(b"two")
            second = sha256_artifact(root)
            (root / "b").mkdir()
            (root / "b" / "model").write_bytes(b"two")
            third = sha256_artifact(root)

            self.assertNotEqual(first, second)
            self.assertNotEqual(second, third)

    def test_artifact_identity_rejects_root_and_descendant_symlinks(self) -> None:
        with TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            artifact = parent / "model"
            artifact.mkdir()
            model = artifact / "model.bin"
            model.write_bytes(b"verified-model")
            root_link = parent / "model-link"
            root_link.symlink_to(artifact, target_is_directory=True)

            with self.assertRaisesRegex(
                HanLPAutoSplitUnavailableError,
                "must not be a symbolic link",
            ):
                sha256_artifact(root_link)

            external = parent / "external.bin"
            external.write_bytes(b"verified-model")
            model.unlink()
            model.symlink_to(external)
            with self.assertRaisesRegex(
                HanLPAutoSplitUnavailableError,
                "must not contain symbolic links",
            ):
                sha256_artifact(artifact)


def _write_bundle(path: Path):
    path.mkdir()
    primary = path / "primary"
    model = path / "model"
    electra = path / "electra"
    for directory in (primary, model, electra):
        directory.mkdir()
    (primary / "model.pt").write_bytes(b"primary")
    (model / "model.pt").write_bytes(b"primary")
    model_config = {
        "encoder": {"transformer": HANLP_BUNDLE_ELECTRA_PATH},
        "tok": {"transform": {"mapper": HANLP_BUNDLE_CHARACTER_TABLE_PATH}},
    }
    (model / "config.json").write_text(json.dumps(model_config), encoding="utf-8")
    (electra / "config.json").write_bytes(b"{}")
    (path / "char_table.json").write_bytes(b"{}")
    release = replace(
        INITIAL_AUTO_SPLIT_POLICY_RELEASE,
        hanlp_primary_artifact_sha256=sha256_artifact(primary),
        hanlp_electra_artifact_sha256=sha256_artifact(electra),
        hanlp_character_table_sha256=sha256_artifact(path / "char_table.json"),
    )
    manifest = {
        "schema_version": HANLP_BUNDLE_SCHEMA_VERSION,
        "primary_artifact_sha256": release.hanlp_primary_artifact_sha256,
        "electra_archive_sha256": release.hanlp_electra_archive_sha256,
        "electra_artifact_sha256": release.hanlp_electra_artifact_sha256,
        "character_table_archive_sha256": (
            release.hanlp_character_table_archive_sha256
        ),
        "character_table_sha256": release.hanlp_character_table_sha256,
        "model_relative_path": "model",
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return replace(release, hanlp_artifact_sha256=sha256_artifact(path))


if __name__ == "__main__":
    unittest.main()
