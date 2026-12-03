"""Explicit configuration files for the standalone Discord Activity demo."""
from pathlib import Path
from dotenv import dotenv_values


def activity_client_secret(path: Path) -> str:
    return dotenv_values(path, interpolate=False).get("DISCORD_CLIENT_SECRET") or ""


def activity_tts_credentials(path: Path) -> tuple[str, str]:
    """Read the existing tts-service developer configuration."""
    values = dotenv_values(path, interpolate=False)
    url = values.get("TTS_SERVICE_URL")
    key = values.get("TTS_SERVICE_API_KEY")
    if not url or not key:
        raise ValueError("TTS config requires TTS_SERVICE_URL and TTS_SERVICE_API_KEY")
    return url, key
