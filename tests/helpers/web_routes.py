"""Deterministic fixtures shared across test owners."""

from __future__ import annotations

from fastapi.routing import APIRouter


def _composed_routes(router: APIRouter):
    for route in router.routes:
        included = getattr(route, "original_router", None)
        if isinstance(included, APIRouter):
            yield from _composed_routes(included)
        else:
            yield route
