"""Typed response mapping for trusted administration routes."""

from __future__ import annotations

from fastapi.responses import RedirectResponse

from anki_builder_app.administration.errors import AdministrationError

from ..responses import redirect


def administration_error_redirect(
    path: str,
    error: AdministrationError,
    *,
    prefix: str = "",
) -> RedirectResponse:
    """Map an expected application failure to a safe redirect."""

    message = str(error)
    if prefix:
        message = f"{prefix}: {message}"
    return redirect(path, error=message)
