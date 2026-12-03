"""Dishka composition helpers for Anki Builder."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .container import ApplicationProviders as ApplicationProviders
    from .container import create_app_container as create_app_container
    from .context import DiscordRequestContext as DiscordRequestContext
    from .fastapi import setup_fastapi_container as setup_fastapi_container

__all__ = [
    "ApplicationProviders",
    "DiscordRequestContext",
    "create_app_container",
    "setup_fastapi_container",
]

_EXPORT_MODULES = {
    "ApplicationProviders": ".container",
    "DiscordRequestContext": ".context",
    "create_app_container": ".container",
    "setup_fastapi_container": ".fastapi",
}


def __getattr__(name: str) -> Any:
    module = _EXPORT_MODULES.get(name)
    if module is None:
        raise AttributeError(name)
    return getattr(import_module(module, __name__), name)
