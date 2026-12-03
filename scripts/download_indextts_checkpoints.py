"""Download and atomically publish one verified IndexTTS2 release."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any

from anki_builder_app.libs.tts.indextts import (
    DEFAULT_INDEXTTS_MODEL_REPO,
    DEFAULT_INDEXTTS_MODEL_REVISION,
    DEFAULT_REQUIRED_CHECKPOINT_FILES,
    validate_immutable_revision,
)


DEFAULT_REQUIRED_FILES = DEFAULT_REQUIRED_CHECKPOINT_FILES
MANIFEST_FILENAME = ".anki-builder-checkpoints.json"
MANIFEST_SCHEMA_VERSION = 2
EPHEMERAL_TOP_LEVEL_PATHS = frozenset({".cache"})
W2V_MODEL_RELATIVE_DIR = Path("hf_cache/w2v-bert-2.0")
W2V_WEIGHT_FILENAMES = (
    "model.safetensors",
    "pytorch_model.bin",
    "tf_model.h5",
    "model.ckpt.index",
    "flax_model.msgpack",
)


def _checkpoint_dir() -> Path:
    configured = os.getenv("INDEXTTS_CHECKPOINT_DIR")
    if configured:
        return Path(configured)
    return Path(os.getenv("INDEXTTS_DIR", "/opt/index-tts")) / "checkpoints"


def _required_files() -> tuple[str, ...]:
    raw = os.getenv("INDEXTTS_REQUIRED_FILES", "")
    configured = (
        DEFAULT_REQUIRED_FILES
        if not raw.strip()
        else tuple(item.strip() for item in raw.split(",") if item.strip())
    )
    if not configured:
        raise ValueError("INDEXTTS_REQUIRED_FILES cannot be empty")
    for relative_path in configured:
        if not _is_safe_relative_path(relative_path) or _is_ephemeral_path(
            relative_path
        ):
            raise ValueError(
                "INDEXTTS_REQUIRED_FILES entries must be canonical relative paths: "
                f"{relative_path!r}"
            )
    if len(set(configured)) != len(configured):
        raise ValueError("INDEXTTS_REQUIRED_FILES cannot contain duplicates")
    return tuple(configured)


def _is_safe_relative_path(relative_path: str) -> bool:
    if not relative_path or "\\" in relative_path:
        return False
    path = PurePosixPath(relative_path)
    return (
        not path.is_absolute()
        and bool(path.parts)
        and ".." not in path.parts
        and path.as_posix() == relative_path
    )


def _is_ephemeral_path(relative_path: str) -> bool:
    path = PurePosixPath(relative_path)
    return (
        relative_path == MANIFEST_FILENAME
        or bool(path.parts and path.parts[0] in EPHEMERAL_TOP_LEVEL_PATHS)
    )


def _runtime_files(checkpoint_dir: Path) -> dict[str, Path]:
    if not checkpoint_dir.is_dir() or checkpoint_dir.is_symlink():
        raise RuntimeError(
            f"IndexTTS checkpoint release is not a regular directory: {checkpoint_dir}"
        )
    files: dict[str, Path] = {}
    for path in checkpoint_dir.rglob("*"):
        relative_path = path.relative_to(checkpoint_dir).as_posix()
        if _is_ephemeral_path(relative_path):
            continue
        if not _is_safe_relative_path(relative_path):
            raise RuntimeError(
                f"IndexTTS release contains an unsafe path: {relative_path!r}"
            )
        if path.is_symlink():
            raise RuntimeError(
                f"IndexTTS release contains a symbolic link: {relative_path}"
            )
        if path.is_file():
            files[relative_path] = path
    return dict(sorted(files.items()))


def _missing_files(
    checkpoint_dir: Path,
    required_files: tuple[str, ...],
) -> list[str]:
    return [
        relative_path
        for relative_path in required_files
        if not (checkpoint_dir / relative_path).is_file()
        or (checkpoint_dir / relative_path).is_symlink()
        or (checkpoint_dir / relative_path).stat().st_size <= 0
    ]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _build_manifest(
    checkpoint_dir: Path,
    *,
    repo_id: str,
    revision: str,
    required_files: tuple[str, ...],
) -> dict[str, Any]:
    missing = _missing_files(checkpoint_dir, required_files)
    if missing:
        raise RuntimeError(
            "required IndexTTS checkpoint files are missing or empty: "
            + ", ".join(missing)
        )
    runtime_files = _runtime_files(checkpoint_dir)
    files: dict[str, dict[str, int | str]] = {}
    for relative_path, path in runtime_files.items():
        files[relative_path] = {
            "size": path.stat().st_size,
            "sha256": _sha256(path),
        }
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "repository": repo_id,
        "revision": revision,
        "required_files": list(required_files),
        "files": files,
    }


def _write_manifest_atomic(checkpoint_dir: Path, manifest: dict[str, Any]) -> None:
    destination = checkpoint_dir / MANIFEST_FILENAME
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{MANIFEST_FILENAME}.",
        dir=checkpoint_dir,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file_obj:
            json.dump(manifest, file_obj, sort_keys=True, separators=(",", ":"))
            file_obj.write("\n")
            file_obj.flush()
            os.fsync(file_obj.fileno())
        os.replace(temporary_path, destination)
        _fsync_directory(checkpoint_dir)
    finally:
        temporary_path.unlink(missing_ok=True)


def _manifest_matches(
    checkpoint_dir: Path,
    *,
    repo_id: str,
    revision: str,
    required_files: tuple[str, ...],
) -> bool:
    manifest_path = checkpoint_dir / MANIFEST_FILENAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        runtime_files = _runtime_files(checkpoint_dir)
    except (OSError, RuntimeError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(manifest, dict):
        return False
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        return False
    if manifest.get("repository") != repo_id or manifest.get("revision") != revision:
        return False
    if manifest.get("required_files") != list(required_files):
        return False
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != set(runtime_files):
        return False
    for relative_path, path in runtime_files.items():
        if not _is_safe_relative_path(relative_path):
            return False
        metadata = files.get(relative_path)
        if not isinstance(metadata, dict):
            return False
        size = metadata.get("size")
        checksum = metadata.get("sha256")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or path.stat().st_size != size
            or not isinstance(checksum, str)
            or len(checksum) != 64
            or any(character not in "0123456789abcdef" for character in checksum)
            or _sha256(path) != checksum
        ):
            return False
    return not _missing_files(checkpoint_dir, required_files)


def _quarantine_path(checkpoint_dir: Path) -> Path:
    return checkpoint_dir.with_name(
        f".{checkpoint_dir.name}.invalid-{uuid.uuid4().hex}"
    )


def _cleanup_quarantines(checkpoint_dir: Path) -> None:
    for path in _release_artifacts(checkpoint_dir, kind="invalid"):
        _remove_path(path)
    _fsync_directory(checkpoint_dir.parent)


def _cleanup_orphan_downloads(checkpoint_dir: Path) -> None:
    """Remove only this release's staging directories left by a killed process."""

    orphaned = _release_artifacts(checkpoint_dir, kind="download")
    if not orphaned:
        return
    for path in orphaned:
        _remove_path(path)
    _fsync_directory(checkpoint_dir.parent)


def _release_artifacts(checkpoint_dir: Path, *, kind: str) -> list[Path]:
    prefix = f".{checkpoint_dir.name}.{kind}-"
    return sorted(
        path
        for path in checkpoint_dir.parent.iterdir()
        if path.name.startswith(prefix)
    )


def _restore_interrupted_publish(
    checkpoint_dir: Path,
    *,
    repo_id: str,
    revision: str,
    required_files: tuple[str, ...],
) -> bool:
    """Recover a verified prior release left by an interrupted directory swap."""

    quarantines = _release_artifacts(checkpoint_dir, kind="invalid")
    if not quarantines:
        return False

    target_exists = checkpoint_dir.exists() or checkpoint_dir.is_symlink()
    if target_exists and _manifest_matches(
        checkpoint_dir,
        repo_id=repo_id,
        revision=revision,
        required_files=required_files,
    ):
        return True

    verified_quarantines = [
        path
        for path in quarantines
        if _manifest_matches(
            path,
            repo_id=repo_id,
            revision=revision,
            required_files=required_files,
        )
    ]
    if len(verified_quarantines) > 1:
        raise RuntimeError(
            "multiple verified interrupted IndexTTS release quarantines require "
            "review: "
            + ", ".join(path.name for path in verified_quarantines)
        )

    if not verified_quarantines:
        if target_exists:
            return False
        if len(quarantines) != 1:
            raise RuntimeError(
                "multiple interrupted IndexTTS release quarantines require review: "
                + ", ".join(path.name for path in quarantines)
            )
        os.replace(quarantines[0], checkpoint_dir)
        _fsync_directory(checkpoint_dir.parent)
        return False

    verified_quarantine = verified_quarantines[0]
    displaced_release: Path | None = None
    try:
        if target_exists:
            displaced_release = _quarantine_path(checkpoint_dir)
            os.replace(checkpoint_dir, displaced_release)
            _fsync_directory(checkpoint_dir.parent)
        os.replace(verified_quarantine, checkpoint_dir)
        _fsync_directory(checkpoint_dir.parent)
        if not _manifest_matches(
            checkpoint_dir,
            repo_id=repo_id,
            revision=revision,
            required_files=required_files,
        ):
            raise RuntimeError(
                "restored IndexTTS checkpoint quarantine did not verify"
            )
    except BaseException:
        if checkpoint_dir.exists() or checkpoint_dir.is_symlink():
            os.replace(checkpoint_dir, verified_quarantine)
            _fsync_directory(checkpoint_dir.parent)
        if displaced_release is not None and not checkpoint_dir.exists():
            os.replace(displaced_release, checkpoint_dir)
            _fsync_directory(checkpoint_dir.parent)
        raise

    return True


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path)


def _remove_ephemeral_metadata(checkpoint_dir: Path) -> None:
    for name in EPHEMERAL_TOP_LEVEL_PATHS:
        _remove_path(checkpoint_dir / name)


def _remove_incomplete_w2v_model(checkpoint_dir: Path) -> None:
    w2v_dir = checkpoint_dir / W2V_MODEL_RELATIVE_DIR
    if w2v_dir.is_dir() and not any(
        (w2v_dir / filename).is_file()
        and (w2v_dir / filename).stat().st_size > 0
        for filename in W2V_WEIGHT_FILENAMES
    ):
        shutil.rmtree(w2v_dir)


def _bootstrap_auxiliary_models(checkpoint_dir: Path) -> None:
    from indextts.utils.model_download import ensure_models_available

    ensure_models_available(str(checkpoint_dir))


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def _release_lock(checkpoint_dir: Path) -> Iterator[None]:
    lock_path = checkpoint_dir.with_name(f".{checkpoint_dir.name}.lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _publish_release(
    temporary_dir: Path,
    checkpoint_dir: Path,
    *,
    repo_id: str,
    revision: str,
    required_files: tuple[str, ...],
) -> None:
    quarantined: Path | None = None
    failed_release: Path | None = None
    published = False
    try:
        if checkpoint_dir.exists() or checkpoint_dir.is_symlink():
            quarantine_candidate = _quarantine_path(checkpoint_dir)
            os.replace(checkpoint_dir, quarantine_candidate)
            quarantined = quarantine_candidate
            _fsync_directory(checkpoint_dir.parent)
        os.replace(temporary_dir, checkpoint_dir)
        published = True
        _fsync_directory(checkpoint_dir.parent)
        if not _manifest_matches(
            checkpoint_dir,
            repo_id=repo_id,
            revision=revision,
            required_files=required_files,
        ):
            raise RuntimeError("published IndexTTS checkpoint manifest did not verify")
    except BaseException:
        if published and (checkpoint_dir.exists() or checkpoint_dir.is_symlink()):
            failed_release = _quarantine_path(checkpoint_dir)
            os.replace(checkpoint_dir, failed_release)
            _fsync_directory(checkpoint_dir.parent)
        if quarantined is not None and not checkpoint_dir.exists():
            os.replace(quarantined, checkpoint_dir)
            quarantined = None
            _fsync_directory(checkpoint_dir.parent)
        if failed_release is not None:
            _remove_path(failed_release)
        raise
    if quarantined is not None:
        _remove_path(quarantined)
    _cleanup_quarantines(checkpoint_dir)


def main() -> None:
    checkpoint_dir = _checkpoint_dir()
    required_files = _required_files()
    repo_id = os.getenv("INDEXTTS_MODEL_REPO", DEFAULT_INDEXTTS_MODEL_REPO).strip()
    if not repo_id:
        raise ValueError("INDEXTTS_MODEL_REPO cannot be empty")
    revision = validate_immutable_revision(
        "INDEXTTS_MODEL_REVISION",
        os.getenv("INDEXTTS_MODEL_REVISION", DEFAULT_INDEXTTS_MODEL_REVISION),
    )
    checkpoint_dir.parent.mkdir(parents=True, exist_ok=True)

    with _release_lock(checkpoint_dir):
        _cleanup_orphan_downloads(checkpoint_dir)
        restored_verified_release = _restore_interrupted_publish(
            checkpoint_dir,
            repo_id=repo_id,
            revision=revision,
            required_files=required_files,
        )
        if restored_verified_release or _manifest_matches(
            checkpoint_dir,
            repo_id=repo_id,
            revision=revision,
            required_files=required_files,
        ):
            _cleanup_quarantines(checkpoint_dir)
            print(
                f"[indextts] Verified existing {repo_id}@{revision} in {checkpoint_dir}",
                flush=True,
            )
            return

        os.environ.setdefault("HF_HOME", str(checkpoint_dir.parent / ".hf-home"))

        from huggingface_hub import snapshot_download

        temporary_dir = Path(
            tempfile.mkdtemp(
                prefix=f".{checkpoint_dir.name}.download-",
                dir=checkpoint_dir.parent,
            )
        )
        print(
            f"[indextts] Downloading {repo_id}@{revision} into a staged release directory",
            flush=True,
        )
        try:
            snapshot_download(
                repo_id=repo_id,
                revision=revision,
                local_dir=str(temporary_dir),
            )
            _remove_incomplete_w2v_model(temporary_dir)
            _bootstrap_auxiliary_models(temporary_dir)
            _remove_ephemeral_metadata(temporary_dir)
            manifest = _build_manifest(
                temporary_dir,
                repo_id=repo_id,
                revision=revision,
                required_files=required_files,
            )
            _write_manifest_atomic(temporary_dir, manifest)
            if not _manifest_matches(
                temporary_dir,
                repo_id=repo_id,
                revision=revision,
                required_files=required_files,
            ):
                raise RuntimeError("staged IndexTTS checkpoint manifest did not verify")
            _publish_release(
                temporary_dir,
                checkpoint_dir,
                repo_id=repo_id,
                revision=revision,
                required_files=required_files,
            )
        finally:
            if temporary_dir.exists():
                _remove_path(temporary_dir)
                _fsync_directory(checkpoint_dir.parent)

    print(
        f"[indextts] Published verified {repo_id}@{revision} in {checkpoint_dir}",
        flush=True,
    )


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
