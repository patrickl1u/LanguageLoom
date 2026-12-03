"""HTTP response builders shared by web feature routers."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi.responses import RedirectResponse


def redirect(
    path: str,
    *,
    message: str = "",
    error: str = "",
) -> RedirectResponse:
    params = {
        key: value
        for key, value in {"message": message, "error": error}.items()
        if value
    }
    separator = "&" if "?" in path else "?"
    suffix = f"{separator}{urlencode(params)}" if params else ""
    return RedirectResponse(f"{path}{suffix}", status_code=303)
