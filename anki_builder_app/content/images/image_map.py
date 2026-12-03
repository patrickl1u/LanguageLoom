"""Image map support using Repository and Null Object patterns."""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Protocol


@dataclass(frozen=True)
class ImageLookup:
    """Image lookup result formatted for Anki media handling."""

    field: str = ""
    path: str = ""


class ImageMapRepository(Protocol):
    """Repository interface for looking up image files by term."""

    def load(self) -> dict[str, str]:
        """Return the underlying image map."""

    def lookup(self, term: str, media_dir: Path) -> ImageLookup:
        """Return the Anki image field and local media path for a term."""


class NullImageMapRepository:
    """Image repository used when no image map is configured or available."""

    def load(self) -> dict[str, str]:
        """Return an empty image map."""
        return {}

    def lookup(self, term: str, media_dir: Path) -> ImageLookup:
        """Return an empty image result."""
        return ImageLookup()


class JsonImageMapRepository:
    """Load image mappings from a JSON file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._map: dict[str, str] | None = None

    def load(self) -> dict[str, str]:
        """Return mappings from term to image filename/path."""
        if self._map is not None:
            return self._map
        if not self.path.exists():
            self._map = {}
            return self._map
        with self.path.open(encoding="utf-8") as file_obj:
            data = json.load(file_obj)
        if not isinstance(data, Mapping):
            raise TypeError(f"image map must be a JSON object: {self.path}")
        self._map = {str(key): str(value) for key, value in data.items()}
        return self._map

    def lookup(self, term: str, media_dir: Path) -> ImageLookup:
        """Return an image result for a term, or an empty result."""
        return build_image_field(term, self.load(), media_dir)


def load_image_map(path: str | Path) -> dict[str, str]:
    """Return an image map loaded from JSON, or an empty map when absent."""
    return JsonImageMapRepository(path).load()


def build_image_field(term: str, image_map: Mapping[str, str], media_dir: Path) -> ImageLookup:
    """Return an Anki image field and media path for a term."""
    filename = str(image_map.get(term, "")).strip()
    if not filename:
        return ImageLookup()
    basename = Path(filename).name
    full_path = media_dir / basename
    return ImageLookup(
        field=f'<img src="{html.escape(basename)}">',
        path=str(full_path),
    )
