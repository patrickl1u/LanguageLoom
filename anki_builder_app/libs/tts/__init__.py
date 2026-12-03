"""TTS adapters whose engines load when a caller requests them."""

from importlib import import_module
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import edge_tts as edge_tts
    from . import ffmpeg as ffmpeg
    from . import indextts as indextts

__all__ = ["edge_tts", "ffmpeg", "indextts"]


def __getattr__(name: str) -> ModuleType:
    if name not in __all__:
        raise AttributeError(name)
    return import_module(f".{name}", __name__)
