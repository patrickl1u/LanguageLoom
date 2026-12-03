"""Filesystem adapter for disposable study-target runtime state."""

from __future__ import annotations

import shutil
from dataclasses import dataclass

from anki_builder_app.configuration.paths import RuntimePathConfig


@dataclass(frozen=True, slots=True)
class FilesystemStudyTargetRuntimeCleanup:
    """Remove target state only from the configured profile runtime root."""

    runtime_paths: RuntimePathConfig

    def remove_target(self, target_id: str) -> None:
        """Best-effort remove one target's disposable runtime directory."""

        try:
            root = (self.runtime_paths.runtime_root / "profiles").resolve()
            target_dir = self.runtime_paths.profile_runtime_dir(target_id).resolve()
            if target_dir != root and root in target_dir.parents:
                shutil.rmtree(target_dir, ignore_errors=True)
        except (OSError, RuntimeError):
            return
