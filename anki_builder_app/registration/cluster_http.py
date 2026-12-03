"""Small in-cluster HTTPS transport for the registration reset adapter."""

from __future__ import annotations

from contextlib import closing
from http.client import HTTPSConnection
import json
from pathlib import Path
import ssl
import time
from typing import Any

_API_HOST = "kubernetes.default.svc"
_MAX_RESPONSE_BYTES = 1024 * 1024
_REQUEST_SECONDS = 10.0


class RegistrationClusterHttp:
    """Fixed TLS peer, rotated projected token, no redirects, proxies or retries."""

    def __init__(self, *, token_path: Path, ca_path: Path) -> None:
        self.token_path = token_path
        self.ca_path = ca_path

    def request(
        self, method: str, path: str, body: dict[str, object] | None = None,
    ) -> dict[str, Any] | None:
        if method not in {"GET", "DELETE"} or not path.startswith(("/api/v1/", "/apis/apps/v1/")):
            raise ValueError("unsupported registration cluster request")
        # Projected service-account tokens rotate without restarting the gateway.
        with self.token_path.open("r", encoding="ascii") as source:
            raw_token = source.read(16385)
        token = raw_token.strip()
        if not token or len(raw_token) > 16384 or any(character.isspace() for character in token):
            raise ValueError("invalid registration cluster credential")
        context = ssl.create_default_context(cafile=str(self.ca_path))
        deadline = time.monotonic() + _REQUEST_SECONDS
        with closing(HTTPSConnection(_API_HOST, context=context, timeout=_REQUEST_SECONDS)) as connection:
            connection.request(method, path, body=json.dumps(body) if body is not None else None,
                               headers={"Authorization": f"Bearer {token}",
                                        "Content-Type": "application/json", "Accept": "application/json"})
            connection.timeout = _remaining(deadline)
            if connection.sock is not None:
                connection.sock.settimeout(connection.timeout)
            with closing(connection.getresponse()) as response:
                if response.status == 404:
                    return None
                if response.status not in {200, 202}:
                    # Never render a cluster response body or credential in errors.
                    raise RuntimeError(f"registration cluster request failed (HTTP {response.status})")
                data = bytearray()
                while True:
                    remaining = _remaining(deadline)
                    if connection.sock is not None:
                        connection.sock.settimeout(remaining)
                    chunk = response.read1(min(65536, _MAX_RESPONSE_BYTES + 1 - len(data)))
                    data.extend(chunk)
                    if len(data) > _MAX_RESPONSE_BYTES:
                        raise ValueError("registration cluster response exceeds size limit")
                    if not chunk:
                        break
        try:
            result = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("invalid registration cluster response") from exc
        if not isinstance(result, dict):
            raise ValueError("invalid registration cluster response")
        return result


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("registration cluster request deadline exceeded")
    return seconds
