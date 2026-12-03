"""Bounded loopback web-server fixtures shared by HTTP and browser tests."""

from __future__ import annotations

import socket
from pathlib import Path
import subprocess
import threading
import time
from types import TracebackType
from typing import Any, Self

import httpx
import uvicorn
from fastapi import FastAPI


class RunningWebServer:
    """Run one FastAPI application through Uvicorn with bounded startup and shutdown."""

    def __init__(self, app: FastAPI, *, timeout_seconds: float = 15.0,
                 port: int | None = None, tls_directory: Path | None = None) -> None:
        self.app = app
        self.timeout_seconds = timeout_seconds
        self.host = "127.0.0.1"
        self.port = port if port is not None else free_port()
        self.base_url = f"{'https' if tls_directory else 'http'}://{self.host}:{self.port}"
        tls: dict[str, Any] = {}
        if tls_directory is not None:
            key, cert = tls_directory / "loopback-key.pem", tls_directory / "loopback-cert.pem"
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
                "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
            ], check=True, capture_output=True, timeout=15)
            key.chmod(0o600)
            tls = {"ssl_keyfile": str(key), "ssl_certfile": str(cert)}
        self._server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=self.host,
                port=self.port,
                access_log=False,
                log_level="warning",
                lifespan="on",
                **tls,
            )
        )
        self._thread = threading.Thread(
            target=self._run,
            name=f"test-web-server-{self.port}",
        )
        self._failure: BaseException | None = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.close()

    def start(self) -> None:
        """Start Uvicorn and wait until its application lifespan is ready."""

        self._thread.start()
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            if self._server.started:
                return
            if not self._thread.is_alive():
                failure = self._failure or RuntimeError("Uvicorn stopped during startup")
                raise RuntimeError("test web server did not start") from failure
            time.sleep(0.01)
        self.close()
        raise TimeoutError(
            f"test web server did not start within {self.timeout_seconds:.1f} seconds"
        )

    def close(self) -> None:
        """Request graceful shutdown and fail if the server thread remains alive."""

        if not self._thread.is_alive():
            return
        self._server.should_exit = True
        self._thread.join(timeout=self.timeout_seconds)
        if self._thread.is_alive():
            self._server.force_exit = True
            self._thread.join(timeout=1.0)
        if self._thread.is_alive():
            raise TimeoutError(
                f"test web server did not stop within {self.timeout_seconds:.1f} seconds"
            )
        if self._failure is not None:
            raise RuntimeError("test web server failed") from self._failure

    def _run(self) -> None:
        try:
            self._server.run()
        except BaseException as exc:  # pragma: no cover - surfaced to the owner thread
            self._failure = exc


class LiveWebTestClient:
    """Small synchronous HTTP client backed by a real loopback ASGI server."""

    def __init__(self, app: FastAPI, *, timeout_seconds: float = 15.0) -> None:
        self.app = app
        self.workflow_container: object | None = None
        self._server = RunningWebServer(app, timeout_seconds=timeout_seconds)
        self._client: httpx.Client | None = None

    @property
    def cookies(self) -> httpx.Cookies:
        return self._require_client().cookies

    def __enter__(self) -> Self:
        self._server.start()
        self._client = httpx.Client(
            base_url=self._server.base_url,
            follow_redirects=True,
            timeout=self._server.timeout_seconds,
        )
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        try:
            if self._client is not None:
                self._client.close()
        finally:
            self._server.close()

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._require_client().get(url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._require_client().post(url, **kwargs)

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return self._require_client().request(method, url, **kwargs)

    def _require_client(self) -> httpx.Client:
        if self._client is None:
            raise RuntimeError("LiveWebTestClient must be entered before use")
        return self._client


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
