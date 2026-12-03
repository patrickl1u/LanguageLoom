"""Identity metadata for privileged administration operations."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True, slots=True)
class AdministrationActor:
    """Authenticated user or anonymous trusted-session administration actor."""

    user_id: int | None = None
    session_fingerprint: str = ""

    @classmethod
    def trusted_web_session(cls, session_id: str) -> "AdministrationActor":
        cleaned = session_id.strip()
        if not cleaned:
            raise ValueError("web operator session id is required")
        fingerprint = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
        return cls(session_fingerprint=fingerprint)

    def audit_details(
        self,
        details: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        result = dict(details or {})
        if self.session_fingerprint:
            result["operator_session"] = self.session_fingerprint
        return result
