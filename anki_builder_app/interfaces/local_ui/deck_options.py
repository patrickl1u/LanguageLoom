"""Local Anki study limits without silently editing a shared preset."""

import hashlib
from typing import Any

from anki.collection import Collection
from anki.decks import UpdateDeckConfigs

from .browser import require_deck


def read_options(col: Collection, deck_id: str) -> dict[str, Any]:
    did = require_deck(col, deck_id)
    if col.decks.get(did)["dyn"]:
        raise ValueError("Choose an ordinary deck to change study limits.")
    info = col.decks.get_deck_configs_for_update(did)
    config = next(item.config for item in info.all_config if item.config.id == info.current_deck.config_id)
    return {
        "deck_id": deck_id, "deck": info.current_deck.name, "preset": config.name,
        "token": hashlib.sha256(info.SerializeToString(deterministic=True)).hexdigest(),
        "new_per_day": config.config.new_per_day,
        "reviews_per_day": config.config.reviews_per_day,
    }


def save_options(col: Collection, deck_id: str, token: str,
                 new_per_day: int, reviews_per_day: int) -> dict[str, Any]:
    current = read_options(col, deck_id)
    if current["token"] != token:
        raise ValueError("Deck options changed. Reopen and review them before saving.")
    if not 0 <= new_per_day <= 9999 or not 0 <= reviews_per_day <= 9999:
        raise ValueError("Daily limits must be between 0 and 9999.")
    did = require_deck(col, deck_id)
    deck = col.decks.get(did)
    if deck["dyn"]:
        raise ValueError("Choose an ordinary deck to change study limits.")
    info = col.decks.get_deck_configs_for_update(did)
    if any(info.current_deck.limits.HasField(key) for key in ("new", "review", "new_today", "review_today")):
        raise ValueError("This deck has per-deck or today-only overrides. Manage them in Anki Desktop.")
    source = next(item for item in info.all_config if item.config.id == info.current_deck.config_id)
    request = UpdateDeckConfigs(
        target_deck_id=did, card_state_customizer=info.card_state_customizer,
        new_cards_ignore_review_limit=info.new_cards_ignore_review_limit,
        fsrs=info.fsrs, apply_all_parent_limits=info.apply_all_parent_limits,
    )
    config = request.configs.add()
    config.CopyFrom(source.config)
    if source.use_count > 1:
        config.id = 0
        config.name = "Local UI: " + current["deck"]
    config.config.new_per_day = new_per_day
    config.config.reviews_per_day = reviews_per_day
    request.limits.CopyFrom(info.current_deck.limits)
    col.decks.update_deck_configs(request)
    return read_options(col, deck_id)
