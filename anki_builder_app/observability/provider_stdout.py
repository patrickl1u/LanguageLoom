"""Standard-output adapter for structured provider events."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .provider_events import ProviderEventContext


class JsonStdoutProviderEventSink:
    """Emit provider events as one JSON object per stdout line."""

    def record(
        self,
        event_type: str,
        *,
        context: ProviderEventContext,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "profile_id": context.profile_id,
            "language_pack_id": context.language_pack_id,
            "card_template_id": context.card_template_id,
            "provider_id": context.provider_id,
            "user_id": context.user_id,
            "guild_id": context.guild_id,
            "channel_id": context.channel_id,
            "details": _json_safe(dict(details or {})),
        }
        print(json.dumps(event, ensure_ascii=False, sort_keys=True), flush=True)


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return repr(value)
