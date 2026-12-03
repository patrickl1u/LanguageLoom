"""Composition of independently owned trusted-administration routers."""

from __future__ import annotations

from fastapi import APIRouter

from .acting import router as acting_router
from .audio_refresh import router as audio_refresh_router
from .onboarding import router as onboarding_router
from .presentation import router as presentation_router
from .settings import router as settings_router
from .sync import router as sync_router
from .targets import router as targets_router
from .users import router as users_router

router = APIRouter()
router.include_router(acting_router)
router.include_router(audio_refresh_router)
router.include_router(onboarding_router)
router.include_router(presentation_router)
router.include_router(settings_router)
router.include_router(sync_router)
router.include_router(targets_router)
router.include_router(users_router)
