"""Bounded Discord Activity handshake/authentication for a read-only synthetic demo."""

from __future__ import annotations

from dataclasses import dataclass, field
import base64
import binascii
import json
import re
import secrets
import time
from typing import Any, Protocol
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True)
class ActivityConfig:
    client_id: str
    public_origin: str
    public_key: str
    client_secret: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9]{6,25}", self.client_id):
            raise ValueError("Configure the Discord application client ID.")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", self.public_key):
            raise ValueError("Configure the Discord application's public verification key.")
        parsed = urlsplit(self.public_origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment or parsed.port):
            raise ValueError("Activity public origin must be an HTTPS hostname without a path or port.")

    @property
    def proxy_origin(self) -> str:
        return f"https://{self.client_id}.discordsays.com"

    @property
    def frame_ancestors(self) -> str:
        return ("'self' https://discord.com https://ptb.discord.com https://canary.discord.com "
                "https://discordapp.com https://ptb.discordapp.com https://canary.discordapp.com")


class ProxyVerifier:
    """Verify Discord's signed proxy context, never the HTTP body or a user claim."""

    def __init__(self, public_key: str) -> None:
        from nacl.signing import VerifyKey

        self.key = VerifyKey(bytes.fromhex(public_key))

    def verify(self, headers: Mapping[str, str]) -> bool:
        from nacl.exceptions import BadSignatureError

        try:
            encoded = headers.get("x-discord-proxy-payload", "")
            signature = headers.get("x-signature-ed25519", "")
            timestamp = headers.get("x-signature-timestamp", "")
            if not encoded or len(encoded) > 16384 or len(signature) > 128 or len(timestamp) > 16:
                return False
            payload = base64.b64decode(encoded, validate=True)
            # Discord's official JS and Python examples use base64 and hex respectively.
            signed = (bytes.fromhex(signature) if re.fullmatch(r"[a-fA-F0-9]{128}", signature)
                      else base64.b64decode(signature, validate=True))
            self.key.verify(payload, signed)
            data = json.loads(payload)
            created, expires = data["created_at"], data["expires_at"]
            now = int(time.time())
            return (type(created) is int and type(expires) is int and str(created) == timestamp
                    and created <= now + 30 and created <= expires and expires > now)
        except (BadSignatureError, ValueError, TypeError, KeyError, binascii.Error, UnicodeError):
            return False


class OAuthPort(Protocol):
    async def exchange(self, code: str) -> dict[str, Any]: ...

    async def close(self) -> None: ...


@dataclass(frozen=True)
class ActivitySession:
    expires: float
    user: dict[str, str]
    access_token: str = field(repr=False)


class DiscordOAuthClient:
    def __init__(self, config: ActivityConfig, client: httpx.AsyncClient) -> None:
        self.config = config
        self.client = client

    async def close(self) -> None:
        await self.client.aclose()

    async def exchange(self, code: str) -> dict[str, Any]:
        try:
            response = await self.client.post("https://discord.com/api/v10/oauth2/token", data={
                "client_id": self.config.client_id, "client_secret": self.config.client_secret,
                "grant_type": "authorization_code", "code": code,
            })
            if not response.is_success:
                raise ValueError("Discord authorization could not be completed. Reopen the Activity to try again.")
            token = response.json()
            if not isinstance(token, dict):
                raise ValueError("Discord returned an invalid authorization response.")
            if (not isinstance(token.get("access_token"), str) or not token["access_token"]
                    or str(token.get("token_type", "")).lower() != "bearer"
                    or "identify" not in str(token.get("scope", "")).split()):
                raise ValueError("Discord did not grant the required identity access.")
            user_response = await self.client.get("https://discord.com/api/v10/users/@me", headers={
                "Authorization": "Bearer " + token["access_token"],
            })
            if not user_response.is_success:
                raise ValueError("Discord identity could not be verified. Reopen the Activity.")
            user = user_response.json()
            if not isinstance(user, dict):
                raise ValueError("Discord returned an invalid identity.")
            if not isinstance(user.get("id"), str) or not user["id"].isdecimal():
                raise ValueError("Discord returned an invalid identity.")
            return {"access_token": token["access_token"],
                    "expires_in": min(1800, max(1, int(token.get("expires_in", 1800)))),
                    "user": {"id": user["id"], "name": str(user.get("global_name") or user.get("username") or "Discord user")}}
        except (httpx.HTTPError, TypeError, KeyError, ValueError) as exc:
            raise ValueError("Discord authentication is unavailable. Reopen the Activity to try again.") from exc


class ActivityService:
    def __init__(self, config: ActivityConfig, oauth: OAuthPort | None) -> None:
        if bool(config.client_secret) != (oauth is not None):
            raise ValueError("Inject an OAuth client exactly when a client secret is configured.")
        self.config = config
        self.oauth = oauth
        self.challenges: dict[str, float] = {}
        self.sessions: dict[str, ActivitySession] = {}
        self.proxy_sessions: dict[str, float] = {}

    async def close(self) -> None:
        self.challenges.clear()
        self.sessions.clear()
        self.proxy_sessions.clear()
        if self.oauth:
            await self.oauth.close()

    def public_config(self) -> dict[str, Any]:
        return {"enabled": True, "client_id": self.config.client_id,
                "auth_enabled": self.oauth is not None,
                "sdk_version": "2.5.0", "scopes": ["identify"]}

    def launch(self, headers: Mapping[str, str]) -> tuple[str, int]:
        """Carry an already-verified launch into unsigned subresource requests."""
        now = time.time()
        self.proxy_sessions = {key: expiry for key, expiry in self.proxy_sessions.items() if expiry > now}
        if len(self.proxy_sessions) >= 128:
            raise ValueError("Too many demo launches. Try again after a few minutes.")
        expires = json.loads(base64.b64decode(headers["x-discord-proxy-payload"]))["expires_at"]
        duration = max(1, min(300, int(expires - now)))
        token = secrets.token_urlsafe(32)
        self.proxy_sessions[token] = min(expires, now + duration)
        return token, duration

    def has_launch(self, token: str) -> bool:
        return self.proxy_sessions.get(token, 0) > time.time()

    def challenge(self) -> dict[str, str]:
        now = time.monotonic()
        self.challenges = {key: expiry for key, expiry in self.challenges.items() if expiry > now}
        if self.oauth is None:
            raise ValueError("OAuth is not configured; the SDK handshake demo remains available.")
        if len(self.challenges) >= 128:
            raise ValueError("Too many authorization attempts. Try again after a few minutes.")
        nonce = secrets.token_urlsafe(32)
        self.challenges[nonce] = now + 300
        return {"challenge": nonce}

    async def authenticate(self, code: str, challenge: str, state: str) -> dict[str, Any]:
        expires = self.challenges.pop(challenge, 0)
        if expires <= time.monotonic() or not secrets.compare_digest(challenge, state):
            raise ValueError("This authorization attempt expired or was already used. Reopen the Activity.")
        if self.oauth is None:
            raise ValueError("OAuth is not configured.")
        result = await self.oauth.exchange(code)
        now = time.monotonic()
        self.sessions = {key: session for key, session in self.sessions.items() if session.expires > now}
        if len(self.sessions) >= 128:
            raise ValueError("The demo session capacity is full. Try again later.")
        session_token = secrets.token_urlsafe(32)
        self.sessions[session_token] = ActivitySession(
            now + result["expires_in"], result["user"], result["access_token"],
        )
        return {"access_token": result["access_token"], "session_token": session_token,
                "user": result["user"]}

    def user(self, authorization: str) -> dict[str, str] | None:
        session = self.session(authorization)
        return session.user if session else None

    def session(self, authorization: str) -> ActivitySession | None:
        if not authorization.startswith("Bearer "):
            return None
        session = self.sessions.get(authorization[7:])
        if session is None or session.expires <= time.monotonic():
            return None
        return session
