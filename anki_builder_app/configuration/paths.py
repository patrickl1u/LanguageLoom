"""Immutable filesystem paths shared by live application workflows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RuntimePathConfig:
    """Filesystem paths used by live app workflows."""

    workspace_root: Path
    data_dir: Path
    runtime_root: Path
    media_dir: Path
    default_image_map_json: Path

    def profile_runtime_dir(
        self,
        profile_id: str,
        language_pack_id: str = "",
        card_template_id: str = "",
    ) -> Path:
        path = self.runtime_root / "profiles" / _path_component(profile_id)
        if language_pack_id:
            path /= _path_component(language_pack_id)
        if card_template_id:
            path /= _path_component(card_template_id)
        return path

    def profile_cache_dir(
        self,
        profile_id: str,
        language_pack_id: str = "",
        card_template_id: str = "",
    ) -> Path:
        return self.profile_runtime_dir(profile_id, language_pack_id, card_template_id) / "cache"

    def profile_media_dir(
        self,
        profile_id: str,
        language_pack_id: str = "",
        card_template_id: str = "",
    ) -> Path:
        return self.profile_runtime_dir(profile_id, language_pack_id, card_template_id) / "media"

    def profile_sense_fallback_cache_path(
        self,
        profile_id: str,
        language_pack_id: str,
        card_template_id: str,
    ) -> Path:
        return self.profile_cache_dir(profile_id, language_pack_id, card_template_id) / "sense_fallback_cache.json"

    def profile_sense_auto_split_cache_path(
        self,
        profile_id: str,
        language_pack_id: str,
        card_template_id: str,
    ) -> Path:
        return (
            self.profile_cache_dir(
                profile_id,
                language_pack_id,
                card_template_id,
            )
            / "sense_auto_split_cache.json"
        )


def _path_component(value: str) -> str:
    return "".join(char if char.isalnum() or char in "._-" else "-" for char in value.strip()).strip("._-") or "default"
