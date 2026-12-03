"""Networkless request provider for display-only Discord tests."""

from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)


class DisplayRequest:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        raise KeyError(dependency)
