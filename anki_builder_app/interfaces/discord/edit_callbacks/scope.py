"""Fresh request-scope execution for long-lived Discord callbacks."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

_DependencyT = TypeVar("_DependencyT")
_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class DiscordEditCallbackScope:
    """Container and resolved profile context retained by Discord views."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def display(self) -> ChineseDisplayFormatter:
        from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request
        return display_for_request(self.container, self.context)


def use_request_service(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    dependency: type[_DependencyT],
    operation: Callable[[_DependencyT], _ResultT],
) -> _ResultT:
    """Resolve exactly one declared capability in a fresh request scope."""

    with container({DiscordRequestContext: context}) as request_container:
        return operation(request_container.get(dependency))
