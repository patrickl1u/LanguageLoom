"""Message handlers for the merged Discord bot."""

from .auto_add import AutoAddCardsMessageHandler
from .edit_word import EditWordMessageHandler
from .translate import TranslateMessageHandler

__all__ = ["AutoAddCardsMessageHandler", "EditWordMessageHandler", "TranslateMessageHandler"]
