"""FastAPI integration for the application Dishka container."""

from __future__ import annotations

from fastapi import FastAPI
from dishka import Container
from dishka.integrations.fastapi import setup_dishka


def setup_fastapi_container(container: Container, app: FastAPI) -> None:
    """Install Dishka HTTP and WebSocket request scopes on the web app."""

    setup_dishka(container, app)
