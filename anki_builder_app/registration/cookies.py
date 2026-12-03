"""Registration VNC cookie encoding."""

from __future__ import annotations


def encode_vnc_cookie(session_id: str, token: str) -> str:
    """Return the session-token cookie payload."""

    return f"{session_id}.{token}"


def decode_vnc_cookie(value: str) -> tuple[str, str] | None:
    """Return session id and token from a VNC cookie."""

    session_id, separator, token = value.partition(".")
    if not separator:
        return None
    session_id = session_id.strip()
    token = token.strip()
    if not session_id or not token:
        return None
    return session_id, token
