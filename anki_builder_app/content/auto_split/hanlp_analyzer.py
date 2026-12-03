"""Verified, lazy, local-only HanLP adapter for Auto-Split."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from threading import RLock
from typing import Protocol, cast

from .models import (
    AutoSplitLinguisticAnalysis,
    AutoSplitLinguisticRole,
    AutoSplitLinguisticToken,
)
from .policy_release import AutoSplitPolicyRelease


class HanLPAutoSplitIdentityMismatchError(RuntimeError):
    """Raised when the configured artifact is not the attested artifact."""


class HanLPAutoSplitUnavailableError(RuntimeError):
    """Raised when the verified local analyzer cannot load or run."""


class HanLPAutoSplitPipeline(Protocol):
    def __call__(
        self,
        sentences: list[str],
        *,
        tasks: list[str],
    ) -> Mapping[str, object]: ...


class _Digest(Protocol):
    def update(self, value: bytes) -> None: ...


PipelineLoader = Callable[[Path], HanLPAutoSplitPipeline]
HANLP_BUNDLE_MODEL_PATH = "/opt/auto-split/hanlp/bundle/model"
HANLP_BUNDLE_ELECTRA_PATH = "/opt/auto-split/hanlp/bundle/electra"
HANLP_BUNDLE_CHARACTER_TABLE_PATH = "/opt/auto-split/hanlp/bundle/char_table.json"
HANLP_BUNDLE_SCHEMA_VERSION = "auto-split-hanlp-bundle-v1"


class VerifiedHanLPAutoSplitAnalyzer:
    """Verify one preprovisioned artifact before loading it exactly once."""

    def __init__(
        self,
        model_path: Path | None,
        release: AutoSplitPolicyRelease,
        *,
        pipeline_loader: PipelineLoader | None = None,
    ) -> None:
        self.model_path = model_path
        self.release = release
        self._pipeline_loader = pipeline_loader or _load_local_pipeline
        self._pipeline: HanLPAutoSplitPipeline | None = None
        self._lock = RLock()

    @property
    def identity(self) -> str:
        return self.release.hanlp_analyzer_identity

    def prepare(self, *, deadline_monotonic: float) -> None:
        _require_deadline(deadline_monotonic)
        with self._lock:
            _require_deadline(deadline_monotonic)
            if self._pipeline is not None:
                return
            path = self.model_path
            if path is None or not path.exists():
                raise HanLPAutoSplitUnavailableError(
                    "the preprovisioned HanLP artifact is unavailable"
                )
            verify_hanlp_bundle(path, self.release)
            _require_deadline(deadline_monotonic)
            try:
                pipeline = self._pipeline_loader(path)
            except Exception as exc:
                if isinstance(exc, TimeoutError):
                    raise
                raise HanLPAutoSplitUnavailableError(
                    "the verified HanLP artifact could not be loaded"
                ) from exc
            _require_deadline(deadline_monotonic)
            self._pipeline = pipeline

    def analyze(
        self,
        sentence: str,
        *,
        deadline_monotonic: float,
    ) -> AutoSplitLinguisticAnalysis:
        self.prepare(deadline_monotonic=deadline_monotonic)
        _require_deadline(deadline_monotonic)
        assert self._pipeline is not None
        try:
            result = self._pipeline([sentence], tasks=["tok", "pos", "srl"])
        except TimeoutError:
            raise
        except Exception as exc:
            raise HanLPAutoSplitUnavailableError(
                "the verified HanLP analyzer failed"
            ) from exc
        _require_deadline(deadline_monotonic)
        try:
            tokens = _first_sentence_values(result, prefix="tok")
            tags = _first_sentence_values(result, prefix="pos")
        except Exception as exc:
            raise HanLPAutoSplitUnavailableError(
                "the verified HanLP analyzer failed"
            ) from exc
        if not tokens or len(tokens) != len(tags):
            raise HanLPAutoSplitUnavailableError(
                "the verified HanLP analyzer returned an invalid token result"
            )
        offset = 0
        analyzed_tokens: list[AutoSplitLinguisticToken] = []
        for token, tag in zip(tokens, tags, strict=True):
            start = sentence.find(token, offset)
            if start < 0:
                raise HanLPAutoSplitUnavailableError(
                    "the verified HanLP analyzer returned an unaligned token"
                )
            end = start + len(token)
            analyzed_tokens.append(AutoSplitLinguisticToken(token, tag, start, end))
            offset = end
        return AutoSplitLinguisticAnalysis(
            analyzer_identity=self.identity,
            tokens=tuple(analyzed_tokens),
            roles=_roles(result),
        )


def sha256_artifact(path: Path) -> str:
    """Hash one file or directory tree with stable relative path framing."""

    digest = hashlib.sha256()
    if path.is_symlink():
        raise HanLPAutoSplitUnavailableError(
            "HanLP artifact must not be a symbolic link"
        )
    if path.is_file():
        _update_file_digest(digest, path)
        return digest.hexdigest()
    if not path.is_dir():
        raise HanLPAutoSplitUnavailableError(
            "HanLP artifact is not a file or directory"
        )
    files: list[Path] = []
    for item in sorted(path.rglob("*")):
        if item.is_symlink():
            raise HanLPAutoSplitUnavailableError(
                "HanLP artifact tree must not contain symbolic links"
            )
        if item.is_dir():
            continue
        if not item.is_file():
            raise HanLPAutoSplitUnavailableError(
                "HanLP artifact tree contains an unsupported entry"
            )
        files.append(item)
    if not files:
        raise HanLPAutoSplitUnavailableError("HanLP artifact directory is empty")
    for item in files:
        digest.update(b"file\0")
        digest.update(item.relative_to(path).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(item.stat().st_size.to_bytes(8, "big"))
        _update_file_digest(digest, item)
    return digest.hexdigest()


def verify_hanlp_bundle(path: Path, release: AutoSplitPolicyRelease) -> str:
    """Verify the complete immutable analyzer bundle and each pinned component."""

    try:
        bundle_digest = sha256_artifact(path)
        primary_digest = sha256_artifact(path / "primary")
        electra_digest = sha256_artifact(path / "electra")
        character_table_digest = sha256_artifact(path / "char_table.json")
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        model_config = json.loads(
            (path / "model" / "config.json").read_text(encoding="utf-8")
        )
    except (OSError, TypeError, ValueError, HanLPAutoSplitUnavailableError) as exc:
        raise HanLPAutoSplitUnavailableError(
            "the preprovisioned HanLP bundle is invalid"
        ) from exc
    expected_manifest = {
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
    try:
        transformer_path = model_config["encoder"]["transformer"]
        character_table_path = model_config["tok"]["transform"]["mapper"]
    except (KeyError, TypeError) as exc:
        raise HanLPAutoSplitUnavailableError(
            "the preprovisioned HanLP bundle configuration is invalid"
        ) from exc
    if (
        bundle_digest != release.hanlp_artifact_sha256
        or primary_digest != release.hanlp_primary_artifact_sha256
        or electra_digest != release.hanlp_electra_artifact_sha256
        or character_table_digest != release.hanlp_character_table_sha256
        or manifest != expected_manifest
        or transformer_path != HANLP_BUNDLE_ELECTRA_PATH
        or character_table_path != HANLP_BUNDLE_CHARACTER_TABLE_PATH
    ):
        raise HanLPAutoSplitIdentityMismatchError(
            "the HanLP bundle identity does not match the policy release"
        )
    return bundle_digest


def _update_file_digest(digest: _Digest, path: Path) -> None:
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)


def _load_local_pipeline(path: Path) -> HanLPAutoSplitPipeline:
    import hanlp

    return cast(HanLPAutoSplitPipeline, hanlp.load(str(path / "model"), devices=-1))


def _first_sentence_values(
    result: Mapping[str, object],
    *,
    prefix: str,
) -> tuple[str, ...]:
    value = next((item for key, item in result.items() if key.startswith(prefix)), None)
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        return ()
    first = value[0]
    if not isinstance(first, Sequence) or isinstance(first, (str, bytes)):
        return ()
    if not all(isinstance(item, str) and item for item in first):
        return ()
    return tuple(first)


def _roles(result: Mapping[str, object]) -> tuple[AutoSplitLinguisticRole, ...]:
    value = next((item for key, item in result.items() if key.startswith("srl")), None)
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        return ()
    roles: list[AutoSplitLinguisticRole] = []
    first = value[0]
    if not isinstance(first, Sequence) or isinstance(first, (str, bytes)):
        return ()
    for frame in first:
        if not isinstance(frame, Sequence) or isinstance(frame, (str, bytes)):
            continue
        predicate = next(
            (
                str(item[0])
                for item in frame
                if isinstance(item, Sequence)
                and not isinstance(item, (str, bytes))
                and len(item) >= 2
                and str(item[1]) == "PRED"
            ),
            "",
        )
        for item in frame:
            if not isinstance(item, Sequence) or len(item) < 2:
                continue
            text, role = str(item[0]), str(item[1])
            if role != "PRED":
                roles.append(AutoSplitLinguisticRole(predicate, text, role))
    return tuple(roles)


def _require_deadline(deadline_monotonic: float) -> None:
    if time.monotonic() >= deadline_monotonic:
        raise TimeoutError("Auto-Split HanLP deadline exceeded")
