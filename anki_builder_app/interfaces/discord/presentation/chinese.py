"""Display-only Chinese script projection, before Discord size limits."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
import re

from anki_builder_app.languages.chinese.script import to_simplified, to_traditional
from anki_builder_app.study_profiles.preferences import ChineseDisplayMode
from .models import DiscordMessagePayload

# Inline destinations require balanced parsing; the other protected tokens are flat.
_PROTECTED = re.compile(
    r"\]\(|https?://[^\s<>]+|<[^>]+>|(?:key|profile|template|note|id)=[^\s|]+"
)


def _link_destination_end(value: str, start: int) -> int | None:
    depth = 1
    quote = ""
    angle = False
    index = start + 2
    while index < len(value):
        char = value[index]
        if char == "\\":
            index += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif angle:
            if char == ">":
                angle = False
        elif char in ("'", '"') and value[index - 1].isspace():
            quote = char
        elif char == "<":
            angle = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        elif char == "\n":
            return None
        index += 1
    return None


def _display_segments(value: str) -> Iterator[tuple[str, bool]]:
    """Separate visible text from verbatim Markdown destinations and identifiers."""
    visible_start = search_start = 0
    while match := _PROTECTED.search(value, search_start):
        end = match.end()
        if match[0] == "](":
            escape_start = match.start()
            while escape_start > 0 and value[escape_start - 1] == "\\":
                escape_start -= 1
            if (match.start() - escape_start) % 2:
                search_start = end
                continue
            destination_end = _link_destination_end(value, match.start())
            if destination_end is None:
                search_start = end
                continue
            end = destination_end
        yield value[visible_start : match.start()], False
        yield value[match.start() : end], True
        visible_start = search_start = end
    yield value[visible_start:], False


_PAIR = re.compile(r"([\u3400-\u9fff]+)\s*/\s*([\u3400-\u9fff]+)")


@dataclass(frozen=True, slots=True)
class ChineseDisplayFormatter:
    mode: ChineseDisplayMode
    language_id: str

    def word(self, traditional: str, simplified: str, *, paired: bool = True) -> str:
        if self.language_id != "zh" or self.mode == "both":
            first = traditional or simplified
            return (
                f"{first} / {simplified}"
                if paired and simplified and simplified != first
                else first
            )
        if self.mode == "simplified":
            return simplified or to_simplified(traditional)
        return traditional or to_traditional(simplified)

    def text(self, value: str) -> str:
        if self.language_id != "zh" or self.mode == "both":
            return value
        convert = to_simplified if self.mode == "simplified" else to_traditional

        def segment(part: str) -> str:
            pieces = []
            start = 0
            for match in _PAIR.finditer(part):
                pieces.append(convert(part[start : match.start()]))
                pieces.append(
                    self.word(match[1], match[2])
                    if to_simplified(match[1]) == to_simplified(match[2])
                    else convert(match[0])
                )
                start = match.end()
            pieces.append(convert(part[start:]))
            return "".join(pieces)

        return "".join(
            part if protected else segment(part)
            for part, protected in _display_segments(value)
        )

    def option(self, value: str, limit: int = 100) -> str:
        value = self.text(value)
        return (
            value
            if len(value) <= limit
            else value[: max(0, limit - 3)].rstrip() + "..."
        )

    def payload(self, payload: DiscordMessagePayload) -> DiscordMessagePayload:
        return replace(
            payload,
            content=self.text(payload.content),
            embeds=tuple(
                replace(
                    embed,
                    title=self.text(embed.title),
                    description=self.text(embed.description),
                    fields=tuple(
                        replace(
                            field,
                            name=self.text(field.name),
                            value=self.text(field.value),
                        )
                        for field in embed.fields
                    ),
                )
                for embed in payload.embeds
            ),
        )


def display_for_request(
    container: DiscordAppContainer, context: DiscordRequestContext
) -> ChineseDisplayFormatter:
    """Resolve fresh preferences through the existing request provider graph."""

    with container({DiscordRequestContext: context}) as request:
        return request.get(ChineseDisplayFormatter)
