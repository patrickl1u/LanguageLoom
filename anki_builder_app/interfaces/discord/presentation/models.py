"""Library-neutral Discord message payload specifications."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class DiscordEmbedFieldSpec:
    """One field in a Discord embed."""

    name: str
    value: str
    inline: bool = False


@dataclass(frozen=True, slots=True)
class DiscordEmbedSpec:
    """Library-neutral subset of a Discord embed."""

    title: str = ""
    description: str = ""
    color: int | None = None
    fields: tuple[DiscordEmbedFieldSpec, ...] = field(default_factory=tuple)
    footer: str = ""


@dataclass(frozen=True, slots=True)
class DiscordMessagePayload:
    """Discord message content plus zero or more embed specs."""

    content: str = ""
    embeds: tuple[DiscordEmbedSpec, ...] = field(default_factory=tuple)
