"""Plugin-style slash command modules for the refactored Discord bot."""

from .registry import register_commands

__all__ = ["register_commands"]
