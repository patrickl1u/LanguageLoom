"""Chinese script conversion helpers."""

from __future__ import annotations

from typing import Any


def _load_opencc() -> type:
    try:
        from opencc import OpenCC
    except ImportError as exc:  # pragma: no cover - exercised in minimal envs
        raise RuntimeError("opencc is required for Chinese script conversion") from exc
    return OpenCC


class ScriptConverter:
    """Small wrapper exposing OpenCC's convert method with a clearer name."""

    def __init__(self, config: str) -> None:
        self._config = config
        self._converter: Any | None = None

    def convert(self, text: str) -> str:
        """Return converted Chinese text."""
        if self._converter is None:
            self._converter = _load_opencc()(self._config)
        return self._converter.convert(text)


cc_t2s = ScriptConverter("t2s")
cc_s2t = ScriptConverter("s2t")


def to_simplified(text: str) -> str:
    """Return simplified Chinese text."""
    return cc_t2s.convert(text)


def to_traditional(text: str) -> str:
    """Return traditional Chinese text."""
    return cc_s2t.convert(text)


def lookup_variants(word: str) -> list[str]:
    """Return unique lookup terms for input, traditional, and simplified forms."""
    traditional = to_traditional(word)
    simplified = to_simplified(traditional)
    return list(dict.fromkeys(term for term in [word, traditional, simplified] if term))
